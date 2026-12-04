#pragma once

#include <cstdint>

namespace mosaico_display_strip {
constexpr int Resolution = 480;
constexpr int Rows = 32;
constexpr int BytesPerPixel = 2;
constexpr int BufferBytes = Resolution * Rows * BytesPerPixel;
constexpr int SctByteLimit = 32767;

// Panel API uses exclusive end coordinates. Check the actual draw window
// without overflowing even when called with malformed signed coordinates.
constexpr bool fits(int x0, int y0, int x1, int y1)
{
    const auto width = static_cast<int64_t>(x1) - x0;
    const auto height = static_cast<int64_t>(y1) - y0;
    return width > 0 && height > 0 &&
           width <= (SctByteLimit - 1) / BytesPerPixel / height;
}

static_assert(Resolution % Rows == 0 && Rows % 2 == 0);
static_assert(fits(0, 0, Resolution, Rows));
}
