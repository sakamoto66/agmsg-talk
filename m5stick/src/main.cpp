#include <M5Unified.h>
#include <NimBLEDevice.h>
#include <NimBLEHIDDevice.h>

// PCとの通信: BLE HID over GATTのゲームパッド(ボタン2個)として接続する。
// 事前にWindows側の「Bluetoothデバイスの追加」でペアリングしておくこと
// (通常のゲームコントローラーと同じ扱い)。ペアリング済みならOSが自動的に
// ジョイスティックとして認識し、PC側はpygame.joystickでボタン状態を読む。
//
// 実際の録音はPC側マイクで行う。M5Stickはボタンのpress/release通知
// (1バイトのinput report。bit0=BtnA, bit1=BtnB)のみを送る。
namespace {

constexpr uint8_t kButtonA = 0x01; // bit0
constexpr uint8_t kButtonB = 0x02; // bit1
constexpr uint8_t kReportId = 1;

// ボタン2個のシンプルなゲームパッドHIDレポート記述子。
// 1バイトのinput report: bit0=Button1, bit1=Button2, bit2-7=padding(定数)。
const uint8_t kReportMap[] = {
    0x05, 0x01, //   Usage Page (Generic Desktop)
    0x09, 0x05, //   Usage (Game Pad)
    0xA1, 0x01, //   Collection (Application)
    0x85, kReportId, //     Report ID
    0x05, 0x09, //     Usage Page (Button)
    0x19, 0x01, //     Usage Minimum (Button 1)
    0x29, 0x02, //     Usage Maximum (Button 2)
    0x15, 0x00, //     Logical Minimum (0)
    0x25, 0x01, //     Logical Maximum (1)
    0x75, 0x01, //     Report Size (1)
    0x95, 0x02, //     Report Count (2)
    0x81, 0x02, //     Input (Data,Var,Abs)
    0x75, 0x06, //     Report Size (6)
    0x95, 0x01, //     Report Count (1)
    0x81, 0x03, //     Input (Const,Var,Abs) - padding
    0xC0,       //   End Collection
};

NimBLEServer*        g_server = nullptr;
NimBLEHIDDevice*      g_hid = nullptr;
NimBLECharacteristic*  g_input = nullptr;
bool                    g_connected = false;
uint8_t                 g_buttons = 0;

class ServerCallbacks : public NimBLEServerCallbacks {
    void onConnect(NimBLEServer* server, NimBLEConnInfo& connInfo) override {
        g_connected = true;
    }
    void onDisconnect(NimBLEServer* server, NimBLEConnInfo& connInfo, int reason) override {
        g_connected = false;
        g_buttons   = 0;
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

void sendReport() {
    if (!g_connected) return;
    g_input->setValue(&g_buttons, 1);
    g_input->notify();
}

// ボタンの状態をビットマスクで更新し、変化があればinput reportを送る。
void setButton(uint8_t mask, bool pressed) {
    uint8_t next = pressed ? static_cast<uint8_t>(g_buttons | mask) : static_cast<uint8_t>(g_buttons & ~mask);
    if (next == g_buttons) return;
    g_buttons = next;
    sendReport();
}

} // namespace

extern "C" void app_main() {
    auto cfg = M5.config();
    M5.begin(cfg);

    M5.Display.setRotation(3);
    M5.Display.setTextSize(2);
    M5.Display.setTextColor(WHITE, BLACK);
    showStatus("Starting...");

    NimBLEDevice::init("agmsg-talk");
    // BLE HIDのinput reportはREAD_ENC/NOTIFYが暗号化されたリンクを要求するため、
    // ボンディング(ペアリング情報の保存)を有効にする。表示/入力デバイスが
    // 無い前提でJust Works(パスキー無し)のペアリングにする。
    NimBLEDevice::setSecurityAuth(/*bonding=*/true, /*mitm=*/false, /*sc=*/true);

    g_server = NimBLEDevice::createServer();
    g_server->setCallbacks(&g_serverCallbacks);

    g_hid = new NimBLEHIDDevice(g_server);
    g_hid->setManufacturer("agmsg-whisper");
    g_hid->setPnp(0x02, 0xE502, 0xA111, 0x0210);
    g_hid->setHidInfo(0x00, 0x01);
    g_hid->setReportMap(const_cast<uint8_t*>(kReportMap), sizeof(kReportMap));
    g_input = g_hid->getInputReport(kReportId);
    g_hid->setBatteryLevel(100);

    NimBLEAdvertising* advertising = NimBLEDevice::getAdvertising();
    advertising->setName("agmsg-talk");
    advertising->setAppearance(HID_GAMEPAD);
    advertising->addServiceUUID(g_hid->getHidService()->getUUID());
    advertising->enableScanResponse(true);
    advertising->start();

    showStatus("Ready");

    while (true) {
        M5.update();

        if (M5.BtnA.wasPressed()) {
            setButton(kButtonA, true);
            showStatus("REC (A)");
        } else if (M5.BtnA.wasReleased()) {
            setButton(kButtonA, false);
            showStatus("Ready");
        }

        if (M5.BtnB.wasPressed()) {
            setButton(kButtonB, true);
            showStatus("REC (B)");
        } else if (M5.BtnB.wasReleased()) {
            setButton(kButtonB, false);
            showStatus("Ready");
        }

        vTaskDelay(pdMS_TO_TICKS(10));
    }
}
