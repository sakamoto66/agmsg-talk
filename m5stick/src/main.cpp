#include <M5Unified.h>
#include <NimBLEDevice.h>

// PCとの通信プロトコル:
//   1バイトnotify: 0x00 = stop, 0x01 = start(claude宛), 0x02 = start(cody宛)
// 実際の録音はPC側マイクで行う。M5Stickはボタンのstart/stop通知のみを送る。
namespace {

constexpr uint8_t kStop        = 0x00;
constexpr uint8_t kAgentClaude = 0x01; // BtnA
constexpr uint8_t kAgentCody   = 0x02; // BtnB

constexpr char kServiceUuid[]     = "b2e7c400-2b34-4a63-91d5-4a2f6b9c1000";
constexpr char kControlCharUuid[] = "b2e7c400-2b34-4a63-91d5-4a2f6b9c1001";

NimBLEServer*         g_server = nullptr;
NimBLECharacteristic* g_controlChar = nullptr;

class ServerCallbacks : public NimBLEServerCallbacks {
    void onDisconnect(NimBLEServer* server, NimBLEConnInfo& connInfo, int reason) override {
        NimBLEDevice::startAdvertising();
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

// start/stopイベントを1バイトnotifyで送信する。キュー詰まり等で失敗したら少し待って再試行する。
void notifyEvent(uint8_t value) {
    if (g_server->getConnectedCount() == 0) {
        showStatus("Not connected");
        vTaskDelay(pdMS_TO_TICKS(500));
        return;
    }

    int retries = 5;
    while (!g_controlChar->notify(&value, 1) && retries-- > 0) {
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

} // namespace

extern "C" void app_main() {
    auto cfg = M5.config();
    M5.begin(cfg);

    M5.Display.setRotation(3);
    M5.Display.setTextSize(2);
    M5.Display.setTextColor(WHITE, BLACK);

    NimBLEDevice::init("M5Whisper");
    g_server = NimBLEDevice::createServer();
    g_server->setCallbacks(&g_serverCallbacks);

    NimBLEService* service = g_server->createService(kServiceUuid);
    g_controlChar = service->createCharacteristic(kControlCharUuid, NIMBLE_PROPERTY::NOTIFY);

    NimBLEAdvertising* advertising = NimBLEDevice::getAdvertising();
    advertising->setName("M5Whisper");
    advertising->addServiceUUID(service->getUUID());
    advertising->enableScanResponse(true);
    advertising->start();

    showStatus("Ready");

    while (true) {
        M5.update();

        if (M5.BtnA.wasPressed()) {
            notifyEvent(kAgentClaude);
            showStatus("REC (claude)");
        } else if (M5.BtnA.wasReleased()) {
            notifyEvent(kStop);
            showStatus("Ready");
        } else if (M5.BtnB.wasPressed()) {
            notifyEvent(kAgentCody);
            showStatus("REC (cody)");
        } else if (M5.BtnB.wasReleased()) {
            notifyEvent(kStop);
            showStatus("Ready");
        }

        vTaskDelay(pdMS_TO_TICKS(10));
    }
}
