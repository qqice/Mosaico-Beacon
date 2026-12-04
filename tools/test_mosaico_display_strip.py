"""Compile and run the CO5300 window guard against actual pixel geometry."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DisplayStripTests(unittest.TestCase):
    def test_actual_rgb565_window_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "strip"
            compile_cmd = shlex.split(os.getenv("CXX", "c++")) + [
                "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT),
                "-x", "c++", "-", "-o", str(binary),
            ]
            subprocess.run(compile_cmd, input=r'''
#include <climits>
#include "main/hal/mosaico/mosaico_display_strip.h"
using namespace mosaico_display_strip;
static_assert(Resolution == 480 && Rows == 32 && BufferBytes == 30720);
static_assert(fits(0, 0, 480, 32) && fits(0, 0, 32, 480));
static_assert(fits(478, 478, 480, 480));  // bottom-right even window
static_assert(fits(0, 0, 16383, 1));    // 32,766 bytes, largest RGB565 payload
static_assert(!fits(0, 0, 16384, 1));   // 32,768 bytes
static_assert(!fits(0, 0, 480, 40) && !fits(0, 0, 480, 120));
static_assert(!fits(0, 0, 0, 2) && !fits(1, 2, 3, 1));
static_assert(!fits(INT_MIN, INT_MIN, INT_MAX, INT_MAX));
int main() {
    for (int width = 2; width <= Resolution; width += 2) {
        for (int height = 2; height <= Resolution; height += 2) {
            if (fits(480-width, 480-height, 480, 480) != (width*height*2 < 32767))
                return 1;
        }
    }
}
''', text=True, check=True)
            subprocess.run([str(binary)], check=True)
