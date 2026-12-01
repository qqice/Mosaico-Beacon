"""Firmware-side provider presentation invariants (no live device/data)."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
VIEW = ROOT / 'main/apps/app_codex_micro/view'
SOURCE = (VIEW/'view_mosaico.cpp').read_text(encoding='utf8')
DOT = (VIEW/'dot_widgets.cpp').read_text(encoding='utf8')


def find_riscv_gxx():
    override = os.environ.get('CXX')
    if compiler := shutil.which(override or 'riscv32-esp-elf-g++'):
        return compiler
    if override:
        raise FileNotFoundError(f'CXX executable not found: {override}')

    roots = [Path.home() / '.espressif']
    if tools_path := os.environ.get('IDF_TOOLS_PATH'):
        roots.insert(0, Path(tools_path).expanduser())
    executable = 'riscv32-esp-elf-g++'
    if os.name == 'nt':
        roots.append(Path('C:/Espressif'))
        executable += '.exe'

    def version_key(path):
        name = path.parents[2].name
        # Legacy esp-* names can start with a release year, not the GCC version.
        version = re.search(r'\d+\.\d+\.\d+', name)
        return (tuple(map(int, version[0].split('.'))) if version else (), name)

    for root in roots:
        candidates = (root / 'tools/riscv32-esp-elf').glob(f'*/riscv32-esp-elf/bin/{executable}')
        for path in sorted(candidates, key=version_key, reverse=True):
            if compiler := shutil.which(str(path)):
                return compiler
    raise FileNotFoundError('riscv32-esp-elf-g++ not found; activate ESP-IDF or set CXX')


class ProviderViewChecks(unittest.TestCase):
    def test_production_constexpr_presentation(self):
        code = r'''
#include "quota_provider_view.h"
#include "dot_patterns.h"
#include <cstring>
#include <utility>
using namespace mosaico_provider;
using mosaico_dot::detail::textLayout;
constexpr bool readings() {
    constexpr uint64_t now=1796031001;
    AgyQuota sample;
    sample.observedEpoch=now-30;
    sample.groups[0].windows[0]={true,0,300,static_cast<uint32_t>(now+100)};
    sample.groups[0].windows[1]={true,7247,10080,static_cast<uint32_t>(now+600)};
    sample.groups[1].windows[0]={true,10000,300,0};
    if (agy(sample,0,0,now).known) return false;
    sample.state=AgyQuotaState::Observed;
    const auto exhausted=agy(sample,0,0,now);
    if (!exhausted.known || exhausted.bp || exhausted.stale || agy(sample,0,0,0).known) return false;
    if (thirdParty(sample,now) || agy(sample,0,0,now+100).known || !agy(sample,0,1,now+100).known) return false;
    if (agy(sample,2,0,now).known || agy(sample,0,2,now).known)return false;
    sample.groups[1].windows[1]={true,10000,10080,static_cast<uint32_t>(now+1000)};
    if (!thirdParty(sample,now) || thirdParty(sample,now+1000))return false;
    sample.state=AgyQuotaState::Stale;
    const auto stale=agy(sample,0,1,now);
    return stale.known && stale.stale && stale.bp==7247 &&
        compactBatteryDots(0)==0 && compactBatteryDots(12)==2 &&
        compactBatteryDots(52)==8 && compactBatteryDots(78)==12 &&
        compactBatteryDots(99)==14 && compactBatteryDots(100)==15 &&
        roundedTenths(9080)==908 && roundedTenths(7247)==725 &&
        roundedTenths(9994)==999 && roundedTenths(9995)==1000;
}
static_assert(readings());
static_assert(dualRowY(0)+48<262 && dualRowY(1)+48<dualRowY(2));
static_assert(awakeCardY(0)+128<awakeCardY(1) && awakeCardY(1)+128<=360);

constexpr int FullChars=6; // 100.0%
constexpr auto dual=textLayout(dualQuotaWidth,48,FullChars,5);
static_assert(dual.pitch==5 && 42+45<dualQuotaRight-dualQuotaWidth && dualQuotaRight<303);
constexpr auto followAgy=textLayout(208,50,FullChars,6);
static_assert(followAgy.pitch==5 && 22+208<239 && 239<250 && 250+208+2<480);
static_assert(65+32<99 && 99+50<153); // 5H/7D tag, percentage and reset
constexpr auto followCodex=textLayout(400,90,2*FullChars+1,12);
static_assert(followCodex.pitch==5 && 40+400+2<480 && 162+90<262);
constexpr auto awakeAgy=textLayout(203,49,FullChars,5);
static_assert(awakeAgy.pitch==5 && 20+46<419-35*awakeAgy.pitch && 8+49<92);
constexpr auto awakeCodexSingle=textLayout(408-40,56,FullChars,8);
constexpr auto awakeCodexDual=textLayout(198-38,56,FullChars,4);
static_assert(awakeCodexSingle.pitch==8 && awakeCodexDual.pitch==4);
static_assert(32<40 && 28<38 && 198<212 && 48+56<160);

int main() {
    for (const auto& c : {std::pair<unsigned,const char*>{7900,"79.0%"},
                           {7860,"78.6%"}, {8352,"83.5%"}, {0,"0.0%"}, {4,"0.0%"},
                           {5,"0.1%"}, {9994,"99.9%"}, {9995,"100.0%"}, {10000,"100.0%"}}) {
        char actual[12]{};
        percent(c.first,actual,sizeof(actual));
        if (std::strcmp(actual,c.second)) return 1;
    }
}
'''
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)/'provider.cpp'
            p.write_text(code, encoding='utf8')
            args = ['-std=c++17','-Wall','-Wextra','-Werror','-I'+str(ROOT/'main'),'-I'+str(VIEW),str(p)]
            binary = Path(td)/'provider'
            for cmd in ([find_riscv_gxx(),'-fsyntax-only',*args],
                        [os.getenv('HOST_CXX','c++'),*args,'-o',str(binary)], [str(binary)]):
                r = subprocess.run(cmd,capture_output=True,text=True)
                self.assertEqual(r.returncode,0,r.stdout+r.stderr)

    def test_bounded_wiring_uses_existing_lock_path(self):
        lock=SOURCE.split('void CodexMicroView::lockDisplay()',1)[1].split('bool CodexMicroView::lockForDebug()',1)[0]
        self.assertLess(lock.index('_lockedAgy=_showAgy'),lock.index('_locked = true'))
        self.assertLess(lock.index('_lockedAgyGroup=_agyGroup'),lock.index('_locked = true'))
        ui=SOURCE.split('void CodexMicroView::refreshProviderQuota(',1)[1].split('// Settings reuse',1)[0]
        for x in ('lv_timer_create','requestRefresh','GetNetworkQuota','setBackLightBrightness','wakeDisplay()'):
            self.assertNotIn(x,ui)
        self.assertIn('mosaico_provider::agy(agy,0,i-1,epoch)',ui) # DUAL always reports Gemini.
        self.assertIn('mosaico_provider::agy(agy,_lockedAgyGroup,i,epoch)',ui)
        self.assertIn('_agyGroup==0?"CC":"GM"',ui)
        self.assertIn('_agyGroup==0?"GEMINI":"CLAUDE"',ui)
        self.assertIn('_lockedAgyGroup==0?"AGY":"CLAUDE"',ui)
        self.assertEqual(ui.count('providerPercentage(reading,pct)'),3)
        self.assertIn('else std::snprintf(out,sizeof(out),"--");',SOURCE)
        self.assertIn('icon == Icon::Battery || icon == Icon::BatteryCompact',DOT)
        self.assertIn('compactBattery && s->valid',DOT)


if __name__ == '__main__':
    unittest.main()
