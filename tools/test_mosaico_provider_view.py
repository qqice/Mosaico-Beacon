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


    def test_lock_battery_on_native_lvgl(self):
        # Compile the actual battery view branch and dot widget against native
        # LVGL; telemetry/charging/external supply are explicit test inputs.
        common = Path(subprocess.check_output(
            ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
            cwd=ROOT, text=True).strip()).parent
        lvgl = Path(os.environ.get('LVGL_SOURCE', ROOT/'components/lvgl'))
        if 'LVGL_SOURCE' not in os.environ and not (lvgl/'lvgl.h').is_file():
            lvgl = common/'components/lvgl'
        self.assertTrue((lvgl/'lvgl.h').is_file(), f'Run fetch_repos.py or set LVGL_SOURCE: {lvgl}')
        refresh = SOURCE.split('void CodexMicroView::refreshBattery(', 1)[1].split(
            'void CodexMicroView::refreshClock(', 1)[0]
        charging = refresh[refresh.index('    _batteryCharging ='):refresh.index('    const bool critical')]
        body = refresh[refresh.index('    _batteryValid ='):]
        view_helpers = SOURCE[SOURCE.index('uint32_t levelColor('):SOURCE.index('constexpr uint32_t dimCachedColor(')]
        view_helpers += SOURCE[SOURCE.index('void place('):SOURCE.index('const char* quality(')]
        view_helpers += SOURCE[SOURCE.index('void hidden('):SOURCE.index('void providerPercentage(')]
        # Reuse the actual widget construction and visibility/position wiring.
        init = SOURCE[SOURCE.index('    _batteryIcon ='):SOURCE.index('    for (size_t i = 0; i < 3;', SOURCE.index('    _batteryIcon ='))]
        init += SOURCE[SOURCE.index('    _lockBatteryIcon ='):SOURCE.index('    initLockSessions();')]
        init += SOURCE[SOURCE.index('    _lockDualBattery=createIcon'):SOURCE.index('    auto* codex=createText(_lockDual')]
        conf = '''
#define LV_COLOR_DEPTH 16
#define LV_MEM_SIZE (256U * 1024U)
#define LV_DPI_DEF 130
#define LV_DRAW_SW_COMPLEX 1
#define LV_FONT_MONTSERRAT_14 1
#define LV_FONT_MONTSERRAT_20 1
'''
        cmake = '''
cmake_minimum_required(VERSION 3.12)
project(LockBatteryTest LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 17)
add_subdirectory("${LVGL_SOURCE}" lvgl)
add_executable(lock_battery_test battery.cpp "${VIEW}/dot_widgets.cpp")
target_include_directories(lock_battery_test PRIVATE "${VIEW}" "${ROOT}/main")
target_link_libraries(lock_battery_test PRIVATE lvgl)
set_target_properties(lock_battery_test PROPERTIES RUNTIME_OUTPUT_DIRECTORY_RELEASE "${CMAKE_BINARY_DIR}")
'''
        code = r'''
#include "dot_widgets.h"
#include "quota_provider_view.h"
#include "lock_session_geometry.h"
#include "hal/mosaico/mosaico_gauge_trust.h"
#include <array>
#include <cstdio>
#include <cstring>
#include <cstdlib>
using namespace mosaico_dot;
using namespace mosaico_provider;
using namespace mosaico_gauge_trust;
constexpr uint32_t Green=0x67E7AE, Gray=0x343A40, Orange=0xD18C37, Gold=0xE9C46A;
CHECK_VIEW_HELPERS
#define CHECK(expr) do { if (!(expr)) { std::fprintf(stderr,"%d: %s\n",__LINE__,#expr); std::exit(1); } } while (0)
struct Fixture {
    lv_obj_t *_root, *_lockPanel, *_lockDual;
    lv_obj_t *_battery, *_batteryIcon, *_boltIcon, *_lockBattery, *_lockBatteryIcon, *_lockFollowBolt;
    lv_obj_t *_lockDualBattery, *_lockDualBatteryText, *_lockDualBolt;
    bool _locked=true, _batteryCharging=false, _batteryValid=false;
    struct {bool external=false;} _chargeSupply;
    struct Input {mosaico_gauge_trust::Reading level; std::optional<bool> charging; bool chargeSoon;};
    void init() {
        _root=lv_screen_active(); panel(_root,0,0,480,480,0);
        _lockPanel=lv_obj_create(_root); panel(_lockPanel,0,0,480,480,0);
        _lockDual=lv_obj_create(_lockPanel); lv_obj_remove_style_all(_lockDual); lv_obj_set_size(_lockDual,480,480);
CHECK_INIT
    }
    void refresh(Input display) {
CHECK_REFRESH
};
static std::array<uint16_t,480*480> buf, frame;
static unsigned draws;
static void flush(lv_display_t* display,const lv_area_t* area,uint8_t* p) {
    CHECK(area->x1==0 && area->y1==0 && area->x2==479 && area->y2==479);
    std::memcpy(frame.data(),p,sizeof(frame)); ++draws; lv_display_flush_ready(display);
}
static unsigned pixel(int x,int y) {return frame[y*480+x];}
static unsigned at(int x,int y,int col,int row) {return pixel(x+4*col+1,y+4*row+1);}
static bool visible(lv_obj_t* o) {return !lv_obj_has_flag(o,LV_OBJ_FLAG_HIDDEN);}
static void caption(lv_obj_t* o,const char* s) {CHECK(std::strcmp(lv_label_get_text(o),s)==0);}
static void location(lv_obj_t* o,int x,int y) {CHECK(lv_obj_get_x(o)==x && lv_obj_get_y(o)==y);}
int main() {
    lv_init();
    auto* disp=lv_display_create(480,480);
    lv_display_set_color_format(disp,LV_COLOR_FORMAT_RGB565);
    lv_display_set_buffers(disp,buf.data(),nullptr,sizeof(buf),LV_DISPLAY_RENDER_MODE_FULL);
    lv_display_set_flush_cb(disp,flush);
    Fixture v; v.init();
    lv_obj_move_foreground(v._lockPanel); // Same z-order as lockDisplay().
    const auto redraw=[&] {lv_obj_update_layout(v._root); lv_refr_now(disp);};
    // Use stock dots as color references: include actual LVGL circle coverage
    // and RGB565 quantization, rather than requiring ideal full-coverage pixels.
    constexpr uint32_t palette[]={0x68C9D6,0x59A4B2,0x39616A,0xE87575,0xC16169,0x7B4349,0x67E7AE,0x26333B,0x72808D,0x343A40};
    for(unsigned i=0;i<sizeof(palette)/sizeof(*palette);++i)
        place(createIcon(v._lockPanel,Icon::Battery,36,palette[i]),int(i)*40,442);
    const auto c=[&](int i) {return at(i*40,442,1,2);};
    const auto run=[&](Source tier,std::optional<uint8_t> percent,bool charging=false,bool external=false,
                       bool warn=false,uint16_t mv=0) {
        v._chargeSupply.external=external; v.refresh({{tier,percent,mv},charging,warn}); redraw();
    };
    run(Source::Hardware,55,true);
    caption(v._lockDualBatteryText,""); caption(v._lockBattery,"55% CHG");
    CHECK(!visible(v._lockFollowBolt) && visible(v._lockDualBolt));
    CHECK(at(423,10,1,2)==c(6));
    run(Source::SoftwareEstimated,55,false,true);
    CHECK(!visible(v._lockDualBatteryText) && !visible(v._lockBattery));
    CHECK(visible(v._lockDualBolt) && !visible(v._lockFollowBolt));
    location(v._lockBatteryIcon,222,334);
    CHECK(at(423,10,1,2)==c(1) && at(423,10,2,5)==c(0));
    for(int row : {2,6}) for(int x : {2,4,6}) {
        if(at(423,10,x,row)!=c(2))
            std::fprintf(stderr,"rail (%d,%d): %04x vs ref %04x\n",x,row,at(423,10,x,row),c(2));
        CHECK(at(423,10,x,row)==c(2));
    }
    CHECK(at(423,10,8,4)==c(1) && c(0)!=c(1) && c(2)!=0 && c(1)!=c(2));
    run(Source::SoftwareEstimated,55,true);
    CHECK(visible(v._lockFollowBolt) && visible(v._lockDualBolt));
    location(v._lockBatteryIcon,204,334); location(v._lockFollowBolt,252,340);
    CHECK(lv_obj_get_width(v._lockFollowBolt)==24 && pixel(265,343)!=0);
    run(Source::VoltageFallback,std::nullopt);
    CHECK(visible(v._lockBattery) && visible(v._lockDualBatteryText));
    caption(v._lockBattery,"?"); caption(v._lockDualBatteryText,"?");
    CHECK(at(423,10,3,0)==c(8) && at(423,10,1,2)==0);
    CHECK(at(lv_obj_get_x(v._lockBatteryIcon),334,3,0)==c(9));
    CHECK(!visible(v._lockFollowBolt) && !visible(v._lockDualBolt));
    run(Source::SoftwareEstimated,55,true);
    run(Source::Hardware,55);
    caption(v._lockDualBatteryText,""); caption(v._lockBattery,"55%");
    CHECK(visible(v._lockBattery) && visible(v._lockDualBatteryText) && !visible(v._lockFollowBolt));
    lv_point_t textSize;
    lv_text_get_size(&textSize,"55%",&lv_font_montserrat_20,0,0,480,LV_TEXT_FLAG_NONE);
    location(v._lockBatteryIcon,mosaico_lock_sessions::batteryRow(textSize.x,textSize.y).iconX,334);
    CHECK(at(423,10,1,2)==c(6));
    run(Source::VoltageFallback,std::nullopt,true,false,false,3950);
    caption(v._lockDualBatteryText,"3.95V"); caption(v._lockBattery,"3.95V CHG");
    CHECK(visible(v._lockDualBolt) && !visible(v._lockFollowBolt));
    for(const auto& sample : std::array<std::array<int,3>,6>{{
          {0,0,0},{20,3,1},{21,4,1},{94,14,5},{99,14,5},{100,15,5}}}) {
        const int pct=sample[0];
        run(Source::SoftwareEstimated,pct);
        CHECK(at(423,10,1,2)==c(pct<=20?4:1));
        CHECK(at(423,10,2,2)==c(pct<=20?5:2));
        for(int x=2;x<=6;++x) for(int y=3;y<=5;++y) {
            const unsigned fill=c(pct<=20?3:0);
            CHECK(at(423,10,x,y)==((x-2)*3+5-y<sample[1]?fill:c(7)));
            CHECK(at(222,334,x,y)==(x-2<sample[2]?fill:0));
        }
    }
    run(Source::SoftwareEstimated,55,false,false,true);
    CHECK(at(423,10,2,5)==c(3) && at(423,10,1,2)==c(4) && at(423,10,2,2)==c(5));
    CHECK(!visible(v._lockFollowBolt) && !visible(v._lockBattery));
    auto count=draws;
    setIcon(v._lockDualBattery,Icon::BatteryCompact,Orange,55,true);
    redraw(); CHECK(draws>count && at(423,10,1,2)!=c(4));
    count=draws;
    setIcon(v._lockDualBattery,Icon::BatteryCompact,Orange,55,true,BatteryStyle::EstimatedWarning);
    redraw(); CHECK(draws>count && at(423,10,1,2)==c(4));
    setIcon(v._lockDualBattery,Icon::BatteryCompact,ProviderUnknown,55,false,BatteryStyle::EstimatedWarning);
    redraw(); CHECK(at(423,10,3,0)==c(8));
    v._locked=false; lv_obj_add_flag(v._lockPanel,LV_OBJ_FLAG_HIDDEN);
    run(Source::SoftwareEstimated,55,false,true);
    caption(v._battery,"~55%");
    CHECK(visible(v._boltIcon) && visible(v._battery));
}
'''
        code = (code.replace('CHECK_VIEW_HELPERS', view_helpers).replace('CHECK_INIT', init)
                .replace('CHECK_REFRESH', charging + body))
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            for name, content in (('CMakeLists.txt', cmake), ('lv_conf.h', conf), ('battery.cpp', code)):
                (work/name).write_text(content, encoding='utf8')
            build = work/'build'
            generator = ['-G', 'Ninja'] if shutil.which('ninja') else []
            binary = build/('lock_battery_test.exe' if os.name == 'nt' else 'lock_battery_test')
            for command in (
                ['cmake', *generator, '-S', temp, '-B', str(build), '-DCMAKE_BUILD_TYPE=Release',
                 f'-DROOT={ROOT}', f'-DVIEW={VIEW}', f'-DLVGL_SOURCE={lvgl.resolve()}', f'-DLV_BUILD_CONF_DIR={work}',
                 '-DCONFIG_LV_BUILD_DEMOS=OFF', '-DCONFIG_LV_BUILD_EXAMPLES=OFF', '-DCONFIG_LV_USE_THORVG_INTERNAL=OFF'],
                ['cmake', '--build', str(build), '--config', 'Release', '--parallel', '4'], [str(binary)]
            ):
                result = subprocess.run(command, capture_output=True, text=True, timeout=240)
                self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-10000:])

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
