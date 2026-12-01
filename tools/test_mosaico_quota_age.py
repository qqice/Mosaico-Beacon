"""Compile and run the production quota age model on the host."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
VIEW = ROOT / "main/apps/app_codex_micro/view"
CPP = r'''
#include "quota_provider_view.h"
#include "dot_patterns.h"
#include <cassert>
#include <cstring>
#include <string_view>
using namespace mosaico_provider;
using State = AgeState;
constexpr uint64_t Receipt = 5'000'000;
constexpr uint32_t Epoch = 1'796'031'001;

void face(const AgeAnchor& anchor, uint64_t nowUs, State state, std::string_view text = {}) {
    const auto badge = anchor.badge(nowUs);
    assert(badge.state == state);
    assert(badge.text().data() == text);
}

void boundaries() {
    AgeAnchor age;
    age.observe({Epoch,0,Receipt},Receipt);
    face(age,Receipt,State::FreshHourglass);
    face(age,Receipt+59'999'999,State::FreshHourglass);
    assert(age.badge(Receipt).nextChangeUs == Receipt+60'000'000);
    face(age,Receipt+60'000'000,State::AgedMinutes,"1m");
    assert(age.badge(Receipt+60'000'000).nextChangeUs == Receipt+120'000'000);
    face(age,Receipt+1'799'999'999,State::AgedMinutes,"29m");
    face(age,Receipt+1'800'000'000,State::AgedMinutes,"30m+");
    face(age,Receipt+7'200'000'000,State::AgedMinutes,"30m+");
    assert(age.badge(Receipt+1'800'000'000).nextChangeUs == UINT64_MAX);
    assert(age.badge(Receipt+1'800'000'000).sameFace(age.badge(Receipt+7'200'000'000)));
}

void independent() {
    QuotaMonitorSnapshot quota;
    quota.bucketCount=1;
    std::strcpy(quota.buckets[0].id,"codex");
    quota.capturedEpoch=Epoch;
    quota.ageSecondsAtReceipt=55;
    quota.receivedAtUs=Receipt;
    quota.agy.state=AgyQuotaState::Observed;
    quota.agy.observedEpoch=Epoch-120;
    quota.serverEpoch=Epoch;
    quota.serverReceivedAtUs=Receipt;
    AgeAnchor codex,agy;
    const auto apply=[&](uint64_t now) {
        codex.observe(codexAgeSample(quota),now);
        agy.observe(agyAgeSample(quota),now);
    };
    apply(Receipt);
    face(codex,Receipt,State::FreshHourglass);
    face(agy,Receipt,State::AgedMinutes,"2m");
    assert(codex.badge(Receipt).nextChangeUs == Receipt+5'000'000);

    // AGY updates, Codex is the same capture with a changed hub age and receipt.
    const auto agyUpdate=Receipt+5'000'000;
    quota.receivedAtUs=quota.serverReceivedAtUs=agyUpdate;
    quota.ageSecondsAtReceipt=0;
    quota.serverEpoch+=5;
    quota.agy.observedEpoch=quota.serverEpoch;
    ++quota.revision;
    apply(agyUpdate);
    face(codex,agyUpdate,State::AgedMinutes,"1m");
    face(agy,agyUpdate,State::FreshHourglass);

    // Codex updates; repeating the AGY sample on a skewed hub wall clock
    // neither ages it too quickly nor moves its original deadline.
    const auto codexUpdate=agyUpdate+10'000'000;
    quota.receivedAtUs=quota.serverReceivedAtUs=codexUpdate;
    ++quota.capturedEpoch;
    quota.ageSecondsAtReceipt=2;
    quota.serverEpoch+=3600;
    ++quota.revision;
    apply(codexUpdate);
    face(codex,codexUpdate,State::FreshHourglass);
    face(agy,codexUpdate,State::FreshHourglass);
    face(agy,agyUpdate+60'000'000,State::AgedMinutes,"1m");
    assert(codex.badge(codexUpdate).nextChangeUs == codexUpdate+58'000'000);

    // Equal Codex epoch and a larger reported age cannot accelerate it either.
    quota.receivedAtUs+=1'000'000;
    quota.ageSecondsAtReceipt=120;
    apply(quota.receivedAtUs);
    face(codex,quota.receivedAtUs,State::FreshHourglass);
}

void invalid() {
    AgeAnchor anchor;
    face(anchor,Receipt,State::Hidden);
    anchor.observe({Epoch,0,Receipt+1},Receipt);
    face(anchor,Receipt,State::Hidden);
    anchor.observe({Epoch,0,0},Receipt);
    face(anchor,Receipt,State::Hidden);
    anchor.observe({0,0,Receipt},Receipt);
    face(anchor,Receipt,State::Hidden);
    anchor.observe({Epoch,0,Receipt},Receipt);
    face(anchor,Receipt-1,State::Hidden);
    face(anchor,Receipt,State::FreshHourglass);

    QuotaMonitorSnapshot quota;
    quota.agy.observedEpoch=Epoch;
    quota.serverEpoch=Epoch+30;
    quota.serverReceivedAtUs=Receipt;
    assert(!agyAgeSample(quota).valid(Receipt)); // not seen
    quota.agy.state=AgyQuotaState::Observed;
    quota.serverEpoch=Epoch-1;
    assert(!agyAgeSample(quota).valid(Receipt)); // source time in the future
    quota.serverEpoch=Epoch+60;
    quota.agy.groups[0].windows[0]={true,8200,300,Epoch+60};
    assert(!agy(quota.agy,0,0,quota.serverEpoch).known); // window expired
    AgeAnchor agyAge;
    agyAge.observe(agyAgeSample(quota),Receipt);
    face(agyAge,Receipt,State::AgedMinutes,"1m");
    quota.agy.state=AgyQuotaState::Unavailable;
    agyAge.observe(agyAgeSample(quota),Receipt);
    face(agyAge,Receipt,State::Hidden);
    quota.agy.state=AgyQuotaState::Stale;
    quota.serverEpoch+=3600;
    agyAge.observe(agyAgeSample(quota),Receipt+1);
    face(agyAge,Receipt+1,State::AgedMinutes,"1m");

    quota.capturedEpoch=Epoch;
    quota.receivedAtUs=Receipt;
    assert(!codexAgeSample(quota).valid(Receipt)); // never received a Codex bucket
    quota.bucketCount=1;
    std::strcpy(quota.buckets[0].id,"other");
    assert(!codexAgeSample(quota).valid(Receipt));
    std::strcpy(quota.buckets[0].id,"codex");
    assert(!quota.available && codexAgeSample(quota).valid(Receipt)); // accepted RAM cache, TTL independent
}

void resumeAndGeometry() {
    AgeAnchor age;
    age.observe({Epoch,21,Receipt},Receipt);
    face(age,Receipt+936'000'000,State::AgedMinutes,"15m");
    assert(age.badge(Receipt+936'000'000).nextChangeUs==Receipt+939'000'000);
    face(age,Receipt+(uint64_t{1}<<32)*1'000+77'000'000,State::AgedMinutes,"30m+");

    using mosaico_dot::detail::textLayout;
    constexpr auto title=awakeTitle(true);
    constexpr auto grouped=textLayout(title.w,title.h,6,5); // GEMINI and CLAUDE
    constexpr auto capped=textLayout(awakeAge.w,awakeAge.h,4,awakeAge.pitch);
    static_assert(grouped.pitch==4 && grouped.width==138);
    static_assert(awakeTitle(false).x+20==34 && awakeTitle(false).w==212);
    static_assert(title.x+20==102 && title.w==144 && awakeGroup.x+awakeGroup.w+20==96);
    static_assert(title.x+grouped.x+20==105 && title.x+grouped.x+20+grouped.width==243);
    static_assert(awakeAge.right-awakeAge.w+20==253);
    static_assert(awakeAge.right+20==322 && awakeAge.right <= awakeCodexButtonX-8);
    static_assert(capped.pitch==3 && capped.width==68);
    static_assert(dualCodexAge.right-ageIconSize==410 && dualCodexAge.iconY==158);
    static_assert(dualAgyAge.right==438 && dualAgyAge.iconY==282);
    static_assert(followCodexAge.right==438 && followCodexAge.iconY==127);
    static_assert(followAgyAge.right==438 && followAgyAge.iconY+128==142);

    constexpr auto claude=textLayout(followAgyTitle.w,followAgyTitle.h,6,5);
    constexpr int left=followAgyTitle.x+claude.x, top=128+followAgyTitle.y+claude.y;
    static_assert(claude.pitch==5 && left==153 && left+claude.width==326);
    static_assert(followAgyAge.right-followAgyAge.w==346); // 20 px clear
    constexpr int shifts[][2]={{0,0},{2,0},{2,2},{0,2},{-2,2},{-2,0},{-2,-2},{0,-2},{2,-2}};
    for (const auto& shift : shifts) {
        assert(left+shift[0]>=0 && top+shift[1]>=0);
        assert(left+claude.width+shift[0]<followAgyAge.right-followAgyAge.w+shift[0]);
        assert(followAgyAge.right+shift[0]<=480 && top+claude.height+shift[1]<=480);
    }
}

int main(int argc,char** argv) {
    assert(argc==2);
    const std::string_view group=argv[1];
    if (group=="boundaries") boundaries();
    else if (group=="independent") independent();
    else if (group=="invalid") invalid();
    else if (group=="resume") resumeAndGeometry();
    else return 1;
}
'''


class QuotaAgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which(os.environ.get("HOST_CXX", "c++"))
        if compiler is None:
            raise FileNotFoundError("Host C++ compiler not found; set HOST_CXX")
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        source = directory / "quota_age.cpp"
        source.write_text(CPP, encoding="utf-8")
        cls.binary = directory / "quota_age"
        build = subprocess.run(
            [compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
             "-I" + str(ROOT / "main"), "-I" + str(VIEW),
             str(source), "-o", str(cls.binary)],
            capture_output=True, text=True)
        if build.returncode:
            raise AssertionError(build.stdout + build.stderr)

    def check_group(self, group):
        run = subprocess.run([str(self.binary), group], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_exact_boundaries_and_dirty_face(self):
        self.check_group("boundaries")

    def test_independent_observations_and_repeats(self):
        self.check_group("independent")

    def test_invalid_age_and_expired_windows(self):
        self.check_group("invalid")

    def test_sleep_and_group_title_geometry(self):
        self.check_group("resume")


if __name__ == "__main__":
    unittest.main()
