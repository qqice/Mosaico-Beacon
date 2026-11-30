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
using namespace mosaico_provider;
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
        roundedTenths(9080)==908 && roundedTenths(7247)==725 && roundedTenths(9999)==999;
}
static_assert(readings());
static_assert(dualRowY(0)+48<262 && dualRowY(1)+48<dualRowY(2));
static_assert(awakeCardY(0)+128<awakeCardY(1) && awakeCardY(1)+128<=360);
'''
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)/'provider.cpp'
            p.write_text(code, encoding='utf8')
            r = subprocess.run([find_riscv_gxx(),'-std=c++17','-Wall','-Wextra','-Werror',
                                '-fsyntax-only','-I'+str(ROOT/'main'),'-I'+str(VIEW),str(p)],
                               capture_output=True,text=True)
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
        self.assertIn('icon == Icon::Battery || icon == Icon::BatteryCompact',DOT)
        self.assertIn('compactBattery && s->valid',DOT)


if __name__ == '__main__':
    unittest.main()
