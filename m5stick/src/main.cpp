#include <M5Unified.h>
#include <NimBLEDevice.h>
#include <esp_heap_caps.h>
#include <esp_log.h>
#include <esp_ns.h>
#include <algorithm>
#include <atomic>

// PCとの通信プロトコル:
//   1) ヘッダ通知: [agent_id(1byte)][pcm_byte_length(4byte, little-endian)]
//   2) 本体通知: 16kHz/mono/16bit の生PCMを (ネゴシエートしたMTU-3) バイトずつ分割して連続notify
namespace {

constexpr uint32_t kSampleRate     = 16000;
constexpr uint32_t kMaxRecordSecs  = 30;
constexpr size_t   kMaxSamples     = kSampleRate * kMaxRecordSecs;
constexpr size_t   kMaxPcmBytes    = kMaxSamples * sizeof(int16_t);
constexpr size_t   kChunkSamples   = kSampleRate / 50;  // 20ms分 = 320サンプル
constexpr size_t   kNsFrameSamples = kSampleRate / 100; // NSは10msフレーム固定(esp_ns.cのアサートによる制約)
constexpr size_t   kWarmupSamples  = kSampleRate * 400 / 1000; // 400ms分。マイクのDCオフセット自動調整が収束するまでのノイズを捨てる
constexpr uint16_t kFallbackMtu    = 23; // 未接続/未ネゴシエーション時のBLEデフォルトMTU

constexpr uint8_t kAgentClaude = 0x01; // BtnA
constexpr uint8_t kAgentCody   = 0x02; // BtnB

constexpr char kServiceUuid[]   = "b2e7c400-2b34-4a63-91d5-4a2f6b9c1000";
constexpr char kAudioCharUuid[] = "b2e7c400-2b34-4a63-91d5-4a2f6b9c1001";

NimBLEServer*         g_server = nullptr;
NimBLECharacteristic* g_audioChar = nullptr;
std::atomic<uint16_t> g_negotiatedMtu{kFallbackMtu};

int16_t* g_pcmBuf = nullptr; // PSRAM上の録音バッファ
ns_handle_t g_nsHandle = nullptr; // esp-sr AFEのノイズサプレッション(WebRTCベース、モデル不要)

class ServerCallbacks : public NimBLEServerCallbacks {
    void onConnect(NimBLEServer* server, NimBLEConnInfo& connInfo) override {
        g_negotiatedMtu = connInfo.getMTU();
    }
    void onDisconnect(NimBLEServer* server, NimBLEConnInfo& connInfo, int reason) override {
        g_negotiatedMtu = kFallbackMtu;
        NimBLEDevice::startAdvertising();
    }
    void onMTUChange(uint16_t mtu, NimBLEConnInfo& connInfo) override {
        g_negotiatedMtu = mtu;
    }
} g_serverCallbacks;

void showStatus(const char* text) {
    M5.Display.fillScreen(BLACK);
    M5.Display.setCursor(
        (M5.Display.width()  - M5.Display.textWidth(text)) / 2,
        (M5.Display.height() - M5.Display.fontHeight())    / 2
    );
    M5.Display.print(text);
}

// buf内のlenバイトを、通知1件あたり(現在MTU-3)バイト以下に分割して送信する。
// notify()がfalse(キュー詰まり等)を返した場合は少し待って再試行する。
void sendChunked(const uint8_t* buf, size_t len) {
    size_t offset = 0;
    while (offset < len) {
        uint16_t mtu = g_negotiatedMtu.load();
        size_t payload = (mtu > 3) ? static_cast<size_t>(mtu - 3) : 20;
        size_t chunkLen = std::min(payload, len - offset);

        int retries = 5;
        while (!g_audioChar->notify(buf + offset, chunkLen) && retries-- > 0) {
            vTaskDelay(pdMS_TO_TICKS(10));
        }
        offset += chunkLen;
        vTaskDelay(pdMS_TO_TICKS(2)); // 送信キューを詰まらせないための小休止
    }
}

void sendRecording(uint8_t agentId, size_t sampleCount) {
    if (sampleCount == 0) {
        return; // ウォームアップ中に離された等、録音本体が無い場合は何もしない
    }

    if (g_server->getConnectedCount() == 0) {
        showStatus("Not connected");
        vTaskDelay(pdMS_TO_TICKS(1000));
        return;
    }

    showStatus("Sending...");

    const uint32_t pcmBytes = static_cast<uint32_t>(sampleCount * sizeof(int16_t));
    uint8_t header[5];
    header[0] = agentId;
    header[1] = static_cast<uint8_t>(pcmBytes & 0xFF);
    header[2] = static_cast<uint8_t>((pcmBytes >> 8) & 0xFF);
    header[3] = static_cast<uint8_t>((pcmBytes >> 16) & 0xFF);
    header[4] = static_cast<uint8_t>((pcmBytes >> 24) & 0xFF);
    sendChunked(header, sizeof(header));

    sendChunked(reinterpret_cast<const uint8_t*>(g_pcmBuf), pcmBytes);
}

// 録音バッファをPSRAMから確保する。失敗時は内蔵RAMへフォールバックする
// (その場合は実質的に最大録音時間が短くなる)。
bool allocatePcmBuffer() {
    g_pcmBuf = static_cast<int16_t*>(heap_caps_malloc(kMaxPcmBytes, MALLOC_CAP_SPIRAM));
    if (g_pcmBuf != nullptr) {
        return true;
    }

    ESP_LOGW("main", "PSRAM allocation failed, falling back to internal RAM");
    g_pcmBuf = static_cast<int16_t*>(heap_caps_malloc(kMaxPcmBytes, MALLOC_CAP_8BIT));
    return g_pcmBuf != nullptr;
}

// g_pcmBuf[0, sampleCount)に対して10msフレーム単位でノイズサプレッションをin-placeで適用する。
void applyNoiseSuppression(size_t sampleCount) {
    if (g_nsHandle == nullptr) {
        return;
    }
    for (size_t off = 0; off + kNsFrameSamples <= sampleCount; off += kNsFrameSamples) {
        ns_process(g_nsHandle, g_pcmBuf + off, g_pcmBuf + off);
    }
}

// ボタンが押されている間だけ録音し、離されるか最大録音時間に達したら停止する。
// 戻り値は実際に録音できたサンプル数。
size_t recordWhileHeld(m5::Button_Class& button, const char* label) {
    showStatus(label);

    // ウォームアップ: ボタン押下直後の一定時間は捨てて、クリック音や
    // マイクの立ち上がりノイズが録音本体に混入しないようにする。
    int16_t warmupBuf[kChunkSamples];
    for (size_t warmed = 0; warmed < kWarmupSamples; warmed += kChunkSamples) {
        M5.Mic.record(warmupBuf, kChunkSamples, kSampleRate, false);
    }

    size_t recorded = 0;
    while (button.isPressed() && recorded + kChunkSamples <= kMaxSamples) {
        M5.Mic.record(g_pcmBuf + recorded, kChunkSamples, kSampleRate, false);
        recorded += kChunkSamples;
        M5.update();
    }

    // M5.Mic.record()は非同期(内部のmic_taskがバックグラウンドで書き込む)なので、
    // 直近のチャンクの書き込みが完了するまで待ってからバッファに触れる。
    while (M5.Mic.isRecording()) {
        vTaskDelay(1);
    }

    applyNoiseSuppression(recorded);

    return recorded;
}

} // namespace

extern "C" void app_main() {
    auto cfg = M5.config();
    M5.begin(cfg);

    M5.Display.setRotation(3);
    M5.Display.setTextSize(2);
    M5.Display.setTextColor(WHITE, BLACK);

    if (!allocatePcmBuffer()) {
        showStatus("Buffer alloc failed");
        while (true) {
            vTaskDelay(pdMS_TO_TICKS(1000));
        }
    }

    // デフォルトのmagnification(16倍)はやや強く、発話の強い部分でクリッピングしやすいため下げる。
    auto micCfg = M5.Mic.config();
    micCfg.magnification = 8;
    // BLEコントローラ(優先度23、CPU0固定)とmain_task(CPU0固定)がCPU0を専有するため、
    // デフォルト設定(優先度2、コア固定なし)のmic_taskがBLE通信中に割り込まれてI2S受信が
    // 同期を崩し、録音に破損したノイズが混入する事象が確認された。CPU1に固定して回避する。
    micCfg.task_pinned_core = 1;
    micCfg.task_priority = 5;
    M5.Mic.config(micCfg);
    M5.Mic.begin();

    // 10ms分(kNsFrameSamples)のフレーム単位でノイズサプレッションをかける。
    // 生成に失敗してもNS無しで動作を継続する。
    g_nsHandle = ns_create(kNsFrameSamples * 1000 / kSampleRate);
    if (g_nsHandle == nullptr) {
        ESP_LOGW("main", "ns_create failed, continuing without noise suppression");
    }

    NimBLEDevice::init("M5Whisper");
    g_server = NimBLEDevice::createServer();
    g_server->setCallbacks(&g_serverCallbacks);

    NimBLEService* service = g_server->createService(kServiceUuid);
    g_audioChar = service->createCharacteristic(kAudioCharUuid, NIMBLE_PROPERTY::NOTIFY);

    NimBLEAdvertising* advertising = NimBLEDevice::getAdvertising();
    advertising->setName("M5Whisper");
    advertising->addServiceUUID(service->getUUID());
    advertising->enableScanResponse(true);
    advertising->start();

    showStatus("Ready");

    while (true) {
        M5.update();

        if (M5.BtnA.wasPressed()) {
            size_t samples = recordWhileHeld(M5.BtnA, "REC (claude)");
            sendRecording(kAgentClaude, samples);
            showStatus("Ready");
        } else if (M5.BtnB.wasPressed()) {
            size_t samples = recordWhileHeld(M5.BtnB, "REC (cody)");
            sendRecording(kAgentCody, samples);
            showStatus("Ready");
        }

        vTaskDelay(pdMS_TO_TICKS(10));
    }
}
