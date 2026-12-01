"""Host C++17 execution of the firmware SOC guard; no board or ESP-IDF required."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUN1 = Path.home() / "Workspace/Mosaico-Beacon/.artifacts/mosaico/battery-incident-20261201/syslog-run1/records.jsonl"
# boot 474, phase 3, DC=FCC=65: all 63 discharging rows and the first two
# plugged-in rows. JSONL SHA-256: 0f4df472e791b7cfd7233b631053fafbb615eb493e3a8a2a1b1ce9e14df8b23b.
# Source line, monotonic ms, mV, mA, average mA, RawCC, RM, SOC, OpStatus, BatteryStatus.
ROWS = """\
5999 75160 4067 -76 -85 65384 62 96 182 16425
6007 135446 4062 -73 -74 65385 62 96 182 16425
6015 195945 4048 -73 -74 65387 62 96 182 16425
6023 256456 4035 -73 -75 65388 62 96 182 16425
6031 316966 4020 -74 -75 65389 62 96 182 16425
6055 377444 3994 -75 -101 65391 62 96 182 16425
6063 437949 3992 -74 -76 65392 62 96 182 16425
6071 498469 3979 -75 -76 65393 62 96 182 16425
6079 558975 3962 -75 -76 65394 62 96 182 16425
6087 619486 3942 -75 -77 65396 62 96 182 16425
6109 680250 3911 -76 -99 65397 62 96 182 16425
6117 740764 3904 -80 -79 65398 62 96 182 16425
6125 801270 3892 -76 -78 65400 62 96 182 16425
6133 861782 3881 -77 -78 65401 62 96 182 16425
6141 922278 3871 -76 -77 65402 62 96 182 16425
6164 982605 3852 -77 -96 65404 62 96 182 16425
6172 1043115 3846 -76 -78 65405 62 96 182 16425
6180 1103724 3835 -76 -78 65406 62 96 182 16425
6188 1164230 3824 -77 -78 65408 62 96 182 16425
6196 1224783 3813 -77 -78 65409 62 96 182 16425
6217 1285442 3780 -104 -109 65411 62 96 182 16425
6241 1346120 3754 -115 -111 65413 62 96 182 16425
6254 1406828 3777 -78 -80 65414 62 96 182 16425
6262 1467323 3769 -78 -79 65415 62 96 182 16425
6270 1527823 3760 -78 -79 65417 62 96 182 16425
6293 1587904 3748 -78 -92 65418 62 96 182 16425
6301 1648415 3743 -79 -80 65419 62 96 182 16425
6309 1708931 3736 -79 -80 65421 62 96 182 16425
6317 1769472 3729 -79 -80 65422 62 96 182 16425
6325 1829976 3722 -79 -80 65424 62 96 182 16425
6347 1890676 3712 -79 -91 65425 62 96 182 16425
6355 1951207 3708 -79 -80 65426 62 96 182 16425
6363 2011699 3702 -79 -80 65428 62 96 182 16425
6371 2072225 3696 -79 -80 65429 62 96 182 16425
6379 2132733 3691 -79 -80 65430 62 96 182 16425
6403 2193253 3660 -105 -110 65432 62 96 182 16425
6426 2254039 3660 -97 -112 65434 62 96 182 16425
6435 2314554 3671 -80 -82 65435 62 96 182 16425
6443 2375088 3662 -79 -80 65437 62 96 182 16425
6451 2435596 3653 -79 -81 65438 62 96 182 16425
6474 2496379 3641 -80 -88 65440 62 96 182 16425
6482 2556890 3633 -79 -80 65441 62 96 182 16425
6490 2617384 3623 -79 -80 65442 62 96 182 16425
6498 2677860 3615 -79 -81 65444 62 96 182 16425
6506 2738371 3605 -80 -81 65445 62 96 182 16425
6529 2798744 3589 -81 -88 65447 4 7 174 16425
6535 2808830 3588 -81 -85 65447 4 7 174 16425
6539 2818971 3581 -86 -84 65447 4 7 174 16425
6545 2829056 3583 -81 -84 65447 4 7 174 16425
6549 2839140 3581 -81 -82 65448 3 5 174 16429
6553 2849224 3579 -81 -82 65448 3 5 174 16429
6557 2859323 3576 -81 -82 65448 3 5 174 16429
6563 2869409 3574 -81 -82 65448 3 5 174 16429
6567 2879499 3567 -86 -82 65449 2 4 174 16429
6573 2889584 3567 -81 -83 65449 2 4 174 16429
6577 2899668 3564 -81 -82 65449 2 4 174 16429
6581 2909750 3561 -81 -82 65449 2 4 174 16429
6585 2919865 3557 -81 -82 65450 1 2 174 16429
6591 2929951 3554 -81 -82 65450 1 2 174 16429
6595 2940035 3545 -87 -82 65450 1 2 174 16429
6601 2950120 3544 -81 -83 65450 1 2 174 16429
6605 2960204 3540 -81 -82 65450 1 2 174 16429
6609 2970290 3534 -84 -82 65451 0 0 174 49197
6613 2980380 3687 70 -26 65451 0 0 174 49197
6619 2990466 3719 70 22 65450 1 2 174 49197
"""

CPP = r"""
#include "mosaico_gauge_trust.h"
#include <cassert>
#include <cstring>
#include <iostream>
#include <string_view>
using namespace mosaico_gauge_trust;

void replay() {
    Guard g;
    Sample s{0,65,0,0,0,0,0,0,true,true,true,false,65};
    unsigned row = 0, line, soc, op, battery;
    while (std::cin >> line >> s.ms >> s.voltageMv >> s.currentMa >> s.averageMa
                   >> s.rawCc >> s.remainingMah >> soc >> op >> battery) {
        ++row;
        s.soc = uint8_t(soc);
        s.eligible = (op & 0x0427) == 0x0026;
        s.fullCharge = battery & 0x0200;
        assert((row <= 63) == (s.currentMa < 0));
        if (row <= 45) assert(s.soc == 96 && s.remainingMah == 62);
        g.observe(s);
        const auto display = g.reading();
        assert(display.source == Source::VoltageFallback && !display.percent && display.voltageMv == s.voltageMv);
        char text[24];
        display.format(text,sizeof(text),g.chargeSoon());
        if (row == 1) assert(std::strcmp(text,"4.06V") == 0);
        if (row == 43) assert(std::strcmp(text,"CHARGE 3.62V") == 0);
        if (row == 63) assert(std::strcmp(text,"CHARGE 3.53V") == 0);
        assert(g.trust() == (row < 5 ? Trust::Unknown : Trust::Untrusted));
        assert(g.chargeSoon() == (row >= 43 && row <= 63));
        if (row == 46) assert(line == 6529 && s.remainingMah == 4 && s.soc == 7);
        if (row == 63) assert(line == 6609 && s.soc == 0 && s.remainingMah == 0);
    }
    assert(row == 65);
}

struct Walk {
    Guard g;
    Sample s{0,65,40,100,3900,-80,-81,62,true,true,true,false,65};
    void step(int cc, int rm, unsigned elapsed = 45000) {
        s.ms += elapsed;
        s.rawCc = uint16_t(int(s.rawCc) + cc);
        s.remainingMah = uint16_t(int(s.remainingMah) - rm);
        s.soc = uint8_t((s.remainingMah * 100 + 32) / 65);
        g.observe(s);
    }
    void window() {
        // Real registers do not update atomically. One integer edge can lead
        // or lag while cumulative discharge still agrees.
        step(1,0); step(0,1,5000); step(1,2); step(1,0); step(1,1); step(1,1);
    }
    void healthy() {
        step(0,0);
        window();
        assert(!g.reading().percent);
        window();
        assert(g.trust() == Trust::Trusted && g.reading().percent == s.soc);
    }
};

void healthy() {
    Walk w;
    w.healthy();
    for (unsigned i=0; i<5; ++i) w.step(1,0);
    assert(w.g.trust() == Trust::Untrusted && w.g.reading().source == Source::SoftwareEstimated);
    w.step(1,14); // EDV-style clamp neither proves tracking nor restores trust.
    assert(w.g.trust() == Trust::Untrusted && w.g.reading().source == Source::SoftwareEstimated);
    w.window();
    assert(w.g.reading().source == Source::SoftwareEstimated);
    w.window();
    assert(w.g.trust() == Trust::Trusted && w.g.reading().percent == w.s.soc);
    while (w.s.remainingMah) w.step(1,1);
    assert(w.g.reading().percent.has_value() && *w.g.reading().percent == 0);
    for (unsigned i=0; i<5; ++i) w.step(1,0); // RM saturates at a genuine empty endpoint.
    assert(w.g.reading().percent.has_value() && *w.g.reading().percent == 0);
    w.s.readable = false;
    w.step(0,0);
    assert(!w.g.reading().percent.has_value());
}

void epoch() {
    Walk w;
    w.s.rawCc = 65529;
    w.step(0,0);
    w.step(1,1);
    assert(w.s.rawCc == 65530);
    w.s.currentMa = w.s.averageMa = -660; // 11 mAh over 60 s, then normal load resumes.
    w.step(11,11,60000);
    assert(w.s.rawCc == 5 && w.g.trust() == Trust::Unknown);
    w.s.currentMa = w.s.averageMa = -80;
    w.window();
    assert(w.g.trust() == Trust::Trusted);

    w.s.fullCharge = true;
    w.s.currentMa = w.s.averageMa = 70;
    w.s.remainingMah = 65;
    w.step(-int(w.s.rawCc),0);
    assert(w.s.rawCc == 0 && w.g.trust() == Trust::Unknown && !w.g.reading().percent);
    w.step(0,0);
    assert(!w.g.reading().percent); // A static fully charged reading does not restore trust.

    w.s.fullCharge = false;
    w.s.currentMa = w.s.averageMa = -80;
    w.window(); w.window(); w.window();
    assert(w.g.trust() == Trust::Trusted);
    w.s.designMah = 3000;
    w.s.eligible = false;
    w.s.remainingMah = 3000;
    w.step(0,0);
    assert(w.g.trust() == Trust::Unknown && !w.g.reading().percent);
    w.s.designMah = 65;
    w.s.eligible = true;
    w.s.remainingMah = 62;
    w.step(0,0);
    assert(!w.g.reading().percent); // nominal capacity / INITCOMP do not confer trust.
    w.window(); w.window();
    assert(w.g.trust() == Trust::Trusted);
    w.g.invalidate(); // explicit reload boundary even if DC appears unchanged
    w.step(0,0);
    assert(w.g.trust() == Trust::Unknown && !w.g.reading().percent);
    w.window(); w.window();
    assert(w.g.trust() == Trust::Trusted);
    w.step(0,0,Guard::MaxGapMs + 1);
    assert(w.g.trust() == Trust::Unknown && !w.g.reading().percent);
}

void interruptions() {
    Walk w;
    w.step(0,0); w.window();
    w.s.counterValid = false;
    w.step(9,0);
    w.s.counterValid = true;
    w.step(0,0); w.window();
    assert(w.g.trust() == Trust::Unknown);
    w.step(10,0,Guard::MaxGapMs + 1);
    assert(w.g.trust() == Trust::Unknown);
    w.window();
    w.s.currentMa = 0; // relaxed despite a still-negative average
    w.step(0,0);
    w.s.currentMa = 70;
    w.step(-2,-2);
    w.s.currentMa = -80;
    w.step(0,0); w.window();
    assert(w.g.trust() == Trust::Unknown);
    for (unsigned i=0; i<5; ++i) w.step(1,0);
    assert(w.g.trust() == Trust::Untrusted);
    w.s.currentMa = w.s.averageMa = 70;
    w.s.fullCharge = true;
    w.s.remainingMah = 65;
    w.step(-int(w.s.rawCc),0);
    w.g.invalidate();
    w.step(0,0);
    assert(w.g.trust() == Trust::Untrusted && !w.g.reading().percent);
}

void loaded_voltage() {
    Walk w;
    w.healthy();
    w.s.voltageMv = 3640;
    w.step(0,0,5000);
    assert(!w.g.chargeSoon() && w.g.reading().percent);
    w.s.voltageMv = 3680;
    w.step(0,0,5000);
    assert(!w.g.chargeSoon());
    w.s.voltageMv = 3640;
    w.step(0,0,5000); w.step(0,0,5000);
    assert(!w.g.chargeSoon());
    w.step(0,0,5000);
    assert(w.g.chargeSoon() && w.g.trust() == Trust::Trusted && !w.g.reading().percent);
    w.s.currentMa = 70;
    w.step(0,0,5000);
    assert(!w.g.chargeSoon() && w.g.reading().percent);
}

Walk stalled_with_anchor() {
    Walk w;
    w.s.rawCc = 65522;
    w.healthy();
    assert(w.s.rawCc == 65532 && w.g.reading().source == Source::Hardware);
    for (unsigned i=0; i<5; ++i) w.step(1,0);
    assert(w.s.rawCc == 1 && w.g.reading().source == Source::SoftwareEstimated);
    return w;
}

void anchored() {
    Walk w = stalled_with_anchor();
    auto display = w.g.reading();
    assert(display.percent == 38); // clamp(30 - 5,0,65), rounded percentage
    char text[24];
    display.format(text,sizeof(text));
    assert(std::strcmp(text,"~38%") == 0);
    w.step(1,0);
    assert(w.g.reading().percent == 37);
    w.s.currentMa = w.s.averageMa = 70;
    w.step(-1,0);
    assert(w.g.reading().percent == 38); // charging moves RawCC backwards
    w.s.currentMa = w.s.averageMa = -80;
    w.s.voltageMv = 3640;
    for (unsigned i=0; i<3; ++i) w.step(0,0,5000);
    assert(w.g.chargeSoon() && w.g.reading().source == Source::VoltageFallback);
    w.s.voltageMv = 3900;
    w.step(0,0);
    assert(w.g.reading().source == Source::VoltageFallback);

    for (unsigned fault=0; fault<4; ++fault) {
        w = stalled_with_anchor();
        if (fault == 0) w.s.counterValid = false;
        if (fault == 1) ++w.s.fullMah;
        if (fault == 2) w.g.invalidate();
        w.step(fault == 3 ? 100 : 0,0);
        assert(w.g.reading().source == Source::VoltageFallback);
        w.s.counterValid = true;
        w.step(1,0);
        assert(w.g.reading().source == Source::VoltageFallback);
    }
}

void measured_full() {
    for (bool witnessed : {true,false}) {
        Walk w;
        w.s.voltageMv = 4159; // Below the independent 4160 mV steady-full path.
        w.s.currentMa = w.s.averageMa = witnessed ? 70 : 0;
        w.s.remainingMah = 65;
        w.step(0,0,10000); w.step(0,0,10000);
        w.s.currentMa = w.s.averageMa = 0;
        w.s.fullCharge = true;
        w.step(0,0,10000);
        assert(w.g.reading().source == (witnessed ? Source::SoftwareEstimated : Source::VoltageFallback));
        w.s.currentMa = w.s.averageMa = -80;
        w.s.fullCharge = false;
        w.step(0,0);
        for (unsigned i=0; i<5; ++i) w.step(1,0);
        assert(w.g.trust() == Trust::Untrusted);
        if (witnessed) {
            assert(w.g.reading().source == Source::SoftwareEstimated && w.g.reading().percent == 92);
            for (unsigned i=0; i<65; ++i) w.step(1,0);
            assert(w.g.reading().source == Source::SoftwareEstimated && w.g.reading().percent == 0);
        } else {
            assert(w.g.reading().source == Source::VoltageFallback);
        }
    }
}

void observe_full(Walk& w, bool reset, unsigned duration = 10000) {
    w.s.voltageMv = 4200;
    w.s.currentMa = w.s.averageMa = 70;
    w.s.remainingMah = 64;
    w.step(0,0,10000);
    w.step(-1,-1,duration);
    w.s.currentMa = w.s.averageMa = 0;
    w.s.fullCharge = true;
    w.step(reset ? -int(w.s.rawCc) : 0,0,10000);
}

void discharge_from_full(Walk& w) {
    w.s.currentMa = w.s.averageMa = -80;
    w.s.fullCharge = false;
    w.step(0,0);
}

void expect_text(const Walk& w, const char* expected) {
    char text[24];
    w.g.reading().format(text,sizeof(text),w.g.chargeSoon());
    assert(std::strcmp(text,expected) == 0);
}

void rest_full() {
    Walk w;
    w.s.voltageMv = 4190;
    w.s.currentMa = w.s.averageMa = 0;
    w.s.remainingMah = 65;
    w.step(0,0,0); // First sample may have a zero boot-relative timestamp.
    expect_text(w,"4.19V");
    w.step(0,0,9999);
    expect_text(w,"4.19V");
    w.step(0,0,1);
    assert(w.g.trust() == Trust::Unknown && w.g.reading().source == Source::SoftwareEstimated);
    expect_text(w,"~100%");

    discharge_from_full(w);
    for (int i=0; i<3; ++i) w.step(1,1);
    expect_text(w,"~95%");
    w.step(1,1); w.step(1,1);
    assert(w.g.reading().source == Source::SoftwareEstimated);
    w.window();
    assert(w.g.reading().source == Source::Hardware);
    for (int i=0; i<5; ++i) w.step(1,0);
    assert(w.g.trust() == Trust::Untrusted);
    expect_text(w,"~77%");
    w.s.voltageMv = 3620;
    for (int i=0; i<3; ++i) w.step(0,0,5000);
    expect_text(w,"CHARGE 3.62V");
}

void floating_full() {
    Walk w;
    w.s.voltageMv = 4207;
    w.s.currentMa = w.s.averageMa = 15;
    w.s.remainingMah = 65;
    w.step(0,0);
    w.s.counterValid = false;
    w.step(0,0,5000);
    w.s.counterValid = true;
    w.step(0,0,5000);
    expect_text(w,"4.20V"); // Interrupted evidence does not count.
    w.step(0,0,10000);
    assert(w.g.trust() == Trust::Unknown && w.g.reading().source == Source::SoftwareEstimated);
    expect_text(w,"~100%");
}

void false_full() {
    for (int example=0; example<3; ++example) {
        Walk w;
        w.s.voltageMv = example == 0 ? 4057 : 4170;
        w.s.currentMa = w.s.averageMa = example == 0 ? -87 : example == 1 ? -50 : 15;
        w.s.remainingMah = example == 1 ? 65 : 62;
        w.s.soc = example == 1 ? 100 : 96; // Use the gauge register, not RM-derived SOC.
        for (w.s.ms=0; w.s.ms<=20000; w.s.ms+=10000) w.g.observe(w.s);
        assert(w.g.reading().source == Source::VoltageFallback);
        expect_text(w,example == 0 ? "4.05V" : "4.17V");
    }
}

void full_tier_transitions() {
    for (bool reset : {false,true}) {
        Walk w;
        observe_full(w,reset);
        assert(w.g.trust() == Trust::Unknown);
        assert(!reset || w.s.rawCc == 0);
        assert(w.g.reading().source == Source::SoftwareEstimated);
        expect_text(w,"~100%");
        discharge_from_full(w);
        for (unsigned i=0; i<3; ++i) w.step(1,1);
        expect_text(w,"~95%");
        w.step(1,1); w.step(1,1);
        assert(w.g.reading().source == Source::SoftwareEstimated);
        w.window();
        assert(w.g.trust() == Trust::Trusted && w.g.reading().source == Source::Hardware);
        expect_text(w,"85%");
    }
    Walk transient;
    observe_full(transient,true,9999);
    assert(transient.g.reading().source == Source::VoltageFallback);

    Walk w;
    w.step(0,0);
    for (unsigned i=0; i<5; ++i) w.step(1,0);
    assert(w.g.trust() == Trust::Untrusted && w.g.reading().source == Source::VoltageFallback);
    observe_full(w,true);
    assert(w.s.rawCc == 0 && w.g.trust() == Trust::Untrusted);
    expect_text(w,"~100%");
    discharge_from_full(w);
    for (unsigned i=0; i<52; ++i) w.step(1,0);
    expect_text(w,"~20%"); // The anchor is still valid even after the warning.
    w.s.voltageMv = 3620;
    w.step(0,0,5000); w.step(0,0,5000);
    assert(!w.g.chargeSoon() && w.g.reading().source == Source::SoftwareEstimated);
    w.step(0,0,5000);
    assert(w.g.chargeSoon() && w.g.reading().source == Source::VoltageFallback);
    expect_text(w,"CHARGE 3.62V");

    w.step(0,51); // EDV settles RM; not itself evidence of tracking.
    w.window();
    assert(w.g.trust() == Trust::Untrusted && w.g.reading().source == Source::VoltageFallback);
    w.window();
    assert(w.g.trust() == Trust::Trusted && w.g.reading().source == Source::Hardware);
    expect_text(w,"6%");
}

void cold_reprovision(); // Actual adapter and HAL reseal code below.

int main(int argc, char** argv) {
    assert(argc == 2);
    const std::string_view which{argv[1]};
    if (which == "replay") replay();
    else if (which == "healthy") healthy();
    else if (which == "epoch") epoch();
    else if (which == "interruptions") interruptions();
    else if (which == "voltage") loaded_voltage();
    else if (which == "anchored") anchored();
    else if (which == "full") measured_full();
    else if (which == "rest_full") rest_full();
    else if (which == "floating_full") floating_full();
    else if (which == "false_full") false_full();
    else if (which == "transitions") full_tier_transitions();
    else if (which == "cold") cold_reprovision();
    else return 1;
}
"""

COLD_CPP = r"""
#include "mosaico_gauge_model.h"
namespace {
using i2c_bus_device_handle_t = uintptr_t;
using i2c_master_dev_handle_t = uintptr_t;
using esp_err_t = int;
using MosaicoGaugeWriteGate = bool (*)(uint16_t);
constexpr int ESP_OK=0, ESP_ERR_INVALID_ARG=-1, ESP_ERR_INVALID_SIZE=-2, ESP_ERR_INVALID_STATE=-3;
constexpr uintptr_t gauge = 1;
ColdReloadGate power;
uint64_t now;
uint16_t op, dc, fcc, normal_gauge_target;
unsigned probes, keys, entries, reinit, seals;
bool warmMatch, failSeal, loseBeforeCfg, failEnter;

int i2c_master_transmit(uintptr_t token, const uint8_t* bytes, size_t len, int) {
    assert(token == gauge && len == 3 && bytes[0] == 0);
    switch (unsigned(bytes[1]) | (unsigned(bytes[2]) << 8)) {
    case 0xffff: if (++keys % 2 == 0) op = 0x00a2; break;
    case 0x0090: ++entries; if (failEnter) return -1; op = 0x04a2; break;
    case 0x0091: ++reinit; op = 0x00a2; dc = fcc = 65; break;
    case 0x0030: ++seals; if (failSeal) return -1; op = 0x00a6; break;
    default: assert(false);
    }
    return ESP_OK;
}

// Binding only: execute production command filtering and production HAL
// cleanup with the minimum post-verification register/transport endpoints.
TRANSPORT

bool gauge_word(uint8_t reg, uint16_t& value) {
    value = reg == 0x3a ? op : reg == 0x3c ? dc : fcc;
    return true;
}
bool gauge_exit_config(bool) { ++reinit; return false; }
void gauge_delay_ms(unsigned) {}
struct Result { bool success, exitAttempted, sealAttempted, powerDeferred; };
Result mosaico_official_gauge_apply(uintptr_t token, uint16_t, MosaicoGaugeWriteGate gate) {
    ++probes;
    mosaico_bq_reset_attempts();
    mosaico_bq_set_write_gate(gate);
    op = 0x00a4; // exact point after vendor verification unseals the gauge
    const uint8_t key[]{0xff,0xff}, enter[]{0x90,0}, exit[]{0x91,0}, seal[]{0x30,0};
    const auto send = [&](const uint8_t* data) { return mosaico_bq_write(token,0,2,data) == ESP_OK; };
    bool success = false;
    if (warmMatch) success = send(seal);
    else if (send(key) && send(key)) {
        if (loseBeforeCfg) power.observe(now,true,-70,-70,false,1);
        success = send(enter) && send(exit) && send(seal);
    }
    mosaico_bq_set_write_gate(nullptr);
    const auto flags = mosaico_bq_get_attempts();
    return {success,bool(flags&1),bool(flags&2),bool(flags&4)};
}

APPLY

bool authorize(uint16_t control) { return power.authorizeBoot(now,control == 0x0090); }
OfficialApply probe() {
    char details[128];
    const auto result = gauge_official_apply_locked(65,details,sizeof(details),false,authorize);
    if (result == OfficialApply::DeferredForPower) power.defer();
    else if (result == OfficialApply::Verified) power.verified();
    return result;
}
void reset_cold() {
    power = {};
    now = 1000;
    op = 0x00a6;
    dc = fcc = 65;
    probes = keys = entries = reinit = seals = 0;
    warmMatch = failSeal = loseBeforeCfg = failEnter = false;
    power.observe(now,true,-70,-75,false,0);
}
void stabilize(bool enumerated) {
    now += 1000; power.observe(now,true,enumerated?0:70,enumerated?0:68,enumerated,0);
    assert(!power.ready(now));
    now += 10000; power.observe(now,true,enumerated?0:70,enumerated?0:68,enumerated,0);
    assert(power.ready(now));
}
}

void cold_reprovision() {
    reset_cold();
    warmMatch = true;
    assert(power.checkProfile(now,false) && probe() == OfficialApply::Verified);
    assert(!keys && !entries && !reinit && seals == 1 && ((op >> 1) & 3) == 3);

    reset_cold();
    dc = fcc = 3000;
    assert(!power.checkProfile(now,true)); // known unsealed factory: no vendor call at all
    assert(!probes && !entries && !reinit);
    power.defer();
    for (unsigned i=0; i<3; ++i) {
        now += 60000;
        power.observe(now,true,-20,-28,true,0); // enumerated USB cannot override discharge
        assert(!power.checkProfile(now,true));
    }
    stabilize(false); // a charge-only supply still qualifies by measured net charge
    assert(power.checkProfile(now,true) && probe() == OfficialApply::Verified);
    assert(probes == 1 && entries == 1 && reinit == 1 && seals == 1 && dc == 65);
    assert(!authorize(0xffff) && !authorize(0x0090));

    reset_cold();
    assert(power.checkProfile(now,false) && probe() == OfficialApply::DeferredForPower);
    assert(probes == 1 && !keys && !entries && !reinit && seals == 1 && ((op >> 1) & 3) == 3);
    assert(!power.checkProfile(now,false)); // 65/65 may still have a mismatched CEDV profile
    stabilize(true);
    loseBeforeCfg = true;
    assert(probe() == OfficialApply::DeferredForPower);
    assert(keys == 2 && !entries && !reinit && seals == 2 && ((op >> 1) & 3) == 3);
    assert(!power.checkProfile(now,false));

    reset_cold();
    failSeal = true;
    assert(probe() == OfficialApply::Failed);
    assert(!entries && !reinit && seals == 1 && ((op >> 1) & 3) != 3);

    reset_cold();
    stabilize(false);
    failEnter = true;
    assert(probe() == OfficialApply::Failed);
    assert(entries == 1 && !reinit && seals == 1);
    assert(!authorize(0xffff) && !authorize(0x0090)); // ambiguous 0090 ACK consumes the allowance
}
"""


class GaugeTrustTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = os.environ.get("HOST_CXX") or shutil.which("c++")
        if not compiler:
            raise RuntimeError("A native C++17 compiler is required (set HOST_CXX)")
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cpp = Path(tmp.name) / "guard.cpp"
        hal_dir = ROOT / "main/hal/mosaico"
        adapter = (hal_dir / "mosaico_official_gauge_driver.c").read_text(encoding="utf-8")
        transport = "static unsigned mosaico_bq_attempts" + adapter.split("static unsigned mosaico_bq_attempts",1)[1].split("// Managed handles",1)[0]
        transport += "static esp_err_t mosaico_bq_write" + adapter.split("static esp_err_t mosaico_bq_write",1)[1].split("#ifndef CONFIG_BQ27220",1)[0]
        hal = (hal_dir / "hal_mosaico.cpp").read_text(encoding="utf-8")
        apply = "enum class OfficialApply" + hal.split("enum class OfficialApply",1)[1].split("struct CapacityTestState",1)[0]
        cpp.write_text(CPP + COLD_CPP.replace("TRANSPORT",transport).replace("APPLY",apply), encoding="utf-8")
        cls.binary = cpp.with_suffix(".exe")
        subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-I", str(ROOT / "main/hal/mosaico"), str(cpp),
                        "-o", str(cls.binary)], check=True)

    def run_case(self, case, data=None):
        result = subprocess.run([str(self.binary), case], input=data, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_run1_boot474_replay(self):
        if RUN1.is_file():
            rows = []
            for line, record in enumerate(RUN1.read_text(encoding="utf-8").splitlines(), 1):
                r = json.loads(record)
                if r["page_boot"] != 474 or r["type"] != "gauge":
                    continue
                g = r["gauge"]
                if g["phase"] != 3 or g["design_mah"] != 65 or g["fcc_mah"] != 65:
                    continue
                if g["current_ma"] >= 0 and line not in (6613, 6619):
                    continue
                self.assertEqual(g["valid_mask"] & 0x6ff, 0x6ff)
                rows.append(" ".join(map(str, (line, r["monotonic_ms"], *(g[key] for key in
                    ("voltage_mv", "current_ma", "average_current_ma", "raw_cc", "remaining_mah",
                     "soc", "operation", "battery"))))))
            self.assertEqual("\n".join(rows), ROWS.strip())
        self.run_case("replay", ROWS)

    def test_healthy_steps_stall_recovery_and_true_zero(self):
        self.run_case("healthy")

    def test_wrap_full_charge_and_reload(self):
        self.run_case("epoch")

    def test_missing_relaxation_and_charge_break_proof(self):
        self.run_case("interruptions")

    def test_debounced_loaded_voltage(self):
        self.run_case("voltage")

    def test_anchored_estimate_wrap_and_fallback(self):
        self.run_case("anchored")

    def test_full_charge_requires_a_same_session_witness(self):
        self.run_case("full")

    def test_full_restart_at_rest_without_fc(self):
        self.run_case("rest_full")

    def test_full_cv_tail_without_fc(self):
        self.run_case("floating_full")

    def test_healthy_voltage_alone_is_not_full_evidence(self):
        self.run_case("false_full")

    def test_full_anchor_and_warning_tier_transitions(self):
        self.run_case("transitions")

    def test_cold_profile_power_gate_and_reseal(self):
        self.run_case("cold")


if __name__ == "__main__":
    unittest.main()
