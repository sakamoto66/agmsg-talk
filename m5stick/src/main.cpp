#include <M5Unified.h>

extern "C" void app_main() {
    auto cfg = M5.config();
    M5.begin(cfg);

    M5.Display.setRotation(3);
    M5.Display.fillScreen(BLACK);
    M5.Display.setTextSize(3);
    M5.Display.setTextColor(WHITE, BLACK);
    M5.Display.setCursor(
        (M5.Display.width()  - M5.Display.textWidth("hello")) / 2,
        (M5.Display.height() - M5.Display.fontHeight())       / 2
    );
    M5.Display.print("hello");

    while (true) {
        M5.update();
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}
