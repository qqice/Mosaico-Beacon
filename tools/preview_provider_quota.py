"""Render 480px quota provider screens from explicit, redacted real snapshots.

No network, hardware access, or bundled account data. Output is a layout preview,
not the LVGL firmware. Point fonts and basic icon masks are shared with firmware.
"""
import argparse
import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont

VIEW = Path(__file__).resolve().parents[1] / 'main/apps/app_codex_micro/view'
SH = timezone(timedelta(hours=8))
W = 480
INK, MUTED, TRACK = '#e9edf2', '#72808d', '#26333b'
GREEN, CYAN, BLUE, PURPLE, GOLD, ROSE = '#67e7ae', '#68c9d6', '#65b6f0', '#9868cd', '#e9c46a', '#f285af'
# Host preview has no device telemetry. These are labelled demonstration states.
BATTERY_DEMOS = {'normal': (78, False), 'low': (12, False),
                 'charging': (52, True), 'unknown': (None, False)}
SESSION_DEMO = ('#9868cd', '#343a40', '#d18c37', '#343a40', '#343a40', '#343a40')


def assets():
    a = (VIEW / 'dot_patterns.h').read_text(encoding='utf-8')
    b = (VIEW / 'dot_widgets.cpp').read_text(encoding='utf-8')
    def glyphs(src):
        return {key: tuple(map(int, rows.split(','))) for key, rows in
                re.findall(r"\{'(.)',\{(\d+(?:,\d+){6})\}\}", src)}
    patterns = glyphs(a) | glyphs(b.split('constexpr detail::Glyph otaGlyphs[] = {', 1)[1].split('};', 1)[0])
    patterns['X'] = (17, 17, 10, 4, 10, 17, 17)
    patterns['/'] = (1, 2, 2, 4, 8, 8, 16)
    masks = b.split('constexpr uint16_t masks[][9] = {', 1)[1].split('};', 1)[0]
    return patterns, [tuple(map(int, m.split(','))) for m in re.findall(r'\{(\d+(?:,\d+){8})\}', masks)]


GLYPHS, MASKS = assets()


def font(size):
    path = Path('C:/Windows/Fonts/arial.ttf')
    return ImageFont.truetype(str(path), size) if path.is_file() else ImageFont.load_default(size=size)


def dot(d, x, y, diam, color):
    assert 0 <= x <= x + diam - 1 < W and 0 <= y <= y + diam - 1 < W
    if diam == 1:
        d.point((x, y), fill=color)
    else:
        d.ellipse((x, y, x + diam - 1, y + diam - 1), fill=color)


def text(d, box, val, pitch, color, align='center'):
    x, y, w, h = box
    if not val:
        return
    cells = len(val) * 6 - 1
    p = min(pitch, w // cells, h // 7)
    assert p > 0
    diam = max(1, p * 7 // 10)
    used = (cells - 1) * p + diam
    x += {'left': 0, 'center': (w-used)//2, 'right': w-used}[align]
    y += (h - 6 * p - diam)//2
    for i, char in enumerate(val):
        for dy, row in enumerate(GLYPHS[char]):
            for dx in range(5):
                if row & (1 << (4-dx)):
                    dot(d, x + (i*6+dx)*p, y + dy*p, diam, color)


def icon(d, x, y, size, which, color):
    if isinstance(which, int):
        rows = MASKS[which]
        n = len(rows)
        hit = lambda i, j: rows[j] & (1 << (n-1-i))
    else:
        n = 13
        dollar = (4, 4, 15, 20, 20, 14, 5, 5, 30, 4, 4)
        def hit(i, j):
            if which == 'card':
                if ((j in (0,12) and 2<=i<=10) or (i in (0,12) and 2<=j<=10)
                        or (j in (1,11) and i in (1,11))):
                    return True
                return 4<=i<=8 and 3<=j<=9 and GLYPHS['R'][j-3] & (1 << (8-i))
            radius = (i-6)**2 + (j-6)**2
            if 29 <= radius <= 40:
                return True
            if which == 'dollar':
                return 4 <= i <= 8 and 1 <= j <= 11 and dollar[j-1] & (1 << (8-i))
            return 4<=i<=8 and 3<=j<=9 and GLYPHS['C'][j-3] & (1 << (8-i))
    step = size // n
    diam = max(1, step * 7 // 10)
    margin = (size - (n-1)*step - diam)//2
    for row in range(n):
        for col in range(n):
            if hit(col, row):
                dot(d, x+margin+col*step, y+margin+row*step, diam, color)


def meter(d, x, y, w, bp, color):
    pitch, rows, diam = 8, 3, 5
    cols = min(200//rows, w//pitch)
    x += (w - ((cols-1)*pitch + diam))//2
    fill = (cols*rows*bp+5000)//10000 if bp is not None else 0
    for col in range(cols):
        for row in range(rows):
            dot(d, x+pitch*col, y+pitch*row, diam, color if col*rows+row < fill else TRACK)


def minute_text(seconds):
    m = max(0, (seconds+59)//60)
    if m >= 1440:
        return f'{m//1440}d{m%1440//60}h'
    if m >= 60:
        return f'{m//60}h{m%60:02}m'
    return f'{m}m'


def level(bp):
    return MUTED if bp is None else (GREEN if bp >= 3000 else (GOLD if bp >= 1000 else '#ee777e'))


def agy_bucket(sample, key, at):
    raw = sample.get('quota', {}).get(key, {})
    fraction, reset = raw.get('remaining_fraction'), raw.get('reset_time')
    if raw.get('disabled') is True or type(fraction) not in (float, int) or not 0 <= fraction <= 1 or not isinstance(reset, str):
        return None, None
    try:
        timestamp = datetime.fromisoformat(reset.replace('Z', '+00:00'))
        if timestamp.tzinfo is None:
            return None, None
        end = int(timestamp.timestamp())
    except (ValueError, OverflowError, OSError):
        return None, None
    if end <= at:
        return None, None
    bp = int((Decimal(str(fraction))*10000).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    return bp, end


def quota_percent(bp):
    if bp is None:
        return '--'
    tenths = min(1000, (bp+5)//10)
    return f'{tenths//10}.{tenths%10}%'


def render(codex, sample, at, selected, agy_group='gemini'):
    im = Image.new('RGB', (W,W), '#000000')
    d = ImageDraw.Draw(im)
    def label(x,y,word,size,color):
        d.text((x,y), word, fill=color, font=font(size), anchor='lt')
    def timer(y, end):
        val = minute_text(end-at) if end else '--'
        color = CYAN if end else MUTED
        width = (len(val)*6-2)*4+2
        icon(d, 439-width-34, y+3, 25, 4, color)
        text(d, (236,y,203,30),val,4,color,'right')
    def round_button(x0, y0, x1, y1, on, caption):
        d.rounded_rectangle((x0,y0,x1,y1), 8, fill='#142634' if on else '#080d11', outline='#446b87' if on else '#22303b',width=1)
        d.text(((x0+x1)//2,(y0+y1)//2),caption,fill='#9ad5ff' if on else '#85929e',font=font(14),anchor='mm')
    caps = codex.get('reset_credits')
    icon(d, 20, 22, 28, 0, MUTED)  # no hardware telemetry in a host preview
    icon(d, 428, 20, 32, 2, MUTED)
    label(395, 25, '--', 18, MUTED)
    if selected == 'codex' and type(caps) is int:
        for i in range(min(3,caps)):
            icon(d, 70+i*34, 22, 28, 'card', '#b399f7')
        if caps > 3:
            label(174, 25, f'+{caps-3}',18,'#b399f7')
    round_button(330,62,397,94,selected=='codex','CODEX')
    round_button(399,62,457,94,selected=='agy','AGY')
    if selected=='agy':
        claude = agy_group == 'claude'
        grouped = any(agy_bucket(sample,'3p-'+window,at)[0] is not None for window in ('5h','weekly'))
        if grouped:
            round_button(34,64,95,102,True,'GM' if claude else 'CC')
        text(d,(102,64,144,40) if grouped else (34,64,212,40),
             'CLAUDE' if claude else 'GEMINI',5,INK)
        prefix = '3p' if claude else 'gemini'
        for y, key, window in ((121,'5h','5H'),(270,'weekly','7D')):
            bp, end = agy_bucket(sample, prefix+'-'+key, at)
            d.rounded_rectangle((20,y,459,y+127), 15, fill='#091116', outline='#202b33', width=1)
            text(d,(40,y+12,70,28),window,4,BLUE,'left')
            text(d,(236,y+8,203,49),quota_percent(bp),5,level(bp),'right')
            meter(d,40,y+64,400,bp,level(bp))
            timer(y+92,end)
    else:
        bucket = codex['buckets'][0]
        text(d,(34,64,286,40),'Pro100' if bucket.get('plan') == 'prolite' else 'CODEX',5,INK,'right')
        windows = [win for win in bucket['windows'] if win] or [{}]
        single = len(windows) == 1
        for i, window in enumerate(windows):
            x, width, offset, pitch = (34,408,40,8) if single else (34+i*212,198,38,4)
            bp, end = window.get('remaining_bp'), window.get('reset_epoch')
            if end and end <= at:
                bp = None
            icon(d,x,126,32 if single else 28,11,level(bp))
            text(d,(x+offset,113,width-offset,56),quota_percent(bp),pitch,level(bp))
            meter(d,x,177,width,bp,level(bp))
            icon(d,x,238,32 if single else 28,4,CYAN)
            text(d,(x+offset,224,width-offset,56),minute_text(end-at) if end else '--',pitch,CYAN)
            duration = window.get('duration_minutes',0)*60
            time_bp = min(10000,max(0,(end-at)*10000//duration)) if end and duration else None
            meter(d,x,289,width,time_bp,CYAN)
        credit = bucket.get('credits',{}).get('balance')
        if credit is not None:
            icon(d,34,350,28,'coin',GOLD)
            label(72,355,f'{int(Decimal(credit))} Credits',20,GOLD)
        promo = codex.get('api_credit',{})
        if promo.get('state')=='ok' and promo.get('expires_epoch',0)>at and type(promo.get('remaining_cents')) is int:
            cents = promo['remaining_cents']
            icon(d,252,350,28,'dollar',ROSE)
            label(286,353,f'${cents//100}.{cents%100:02}',20,ROSE)
            label(286,380,datetime.fromtimestamp(promo['expires_epoch'],SH).strftime('%m/%d'),15,'#b37942')
    now = datetime.fromtimestamp(at,SH)
    icon(d, 20, 435, 26, 7, PURPLE)
    text(d,(48,426,180,48),now.strftime('%H:%M'),6,PURPLE)
    text(d,(270,426,180,48),now.strftime('%m/%d'),6,PURPLE)
    return im


def lock_window(bp, end, at):
    """A reset boundary invalidates remaining quota until a new snapshot arrives."""
    if type(bp) is not int or not 0 <= bp <= 10000 or type(end) is not int or end <= at:
        return '--', '--', None
    return quota_percent(bp), minute_text(end-at), bp


def battery_color(soc):
    return '#72808d' if soc is None else '#e87575' if soc <= 20 else '#d6b46a' if soc <= 50 else GREEN


def battery_badge(d, soc, charging):
    """The existing 9×9 battery silhouette, rendered entirely as spaced dots."""
    x, y = 421, 8
    p, diam = 4, 2
    c = battery_color(soc)
    if soc is None:
        icon(d,x,y,40,8,c)
    else:
        # Five columns, filled left to right, bottom dot first within a column.
        filled = 15 if soc == 100 else min(14, (15*soc+99)//100)
        for j in range(2,7):
            for i in range(1,9):
                edge = i<=7 if j in (2,6) else i in (1,7) or (i==8 and j==4)
                if edge:
                    dot(d,x+3+i*p,y+3+j*p,diam,c)
                elif 3<=j<=5 and 2<=i<=6:
                    n = (i-2)*3 + 5-j
                    dot(d,x+3+i*p,y+3+j*p,diam,c if n<filled else TRACK)
    if charging:
        icon(d,391,12,27,3,GOLD)


def legacy_footer(d, soc, charging):
    color=battery_color(soc)
    label='?' if soc is None else f'{soc}%'
    f=font(20)
    label_w=round(f.getlength(label))
    x=(480-(48+label_w+(24 if charging else 0)))//2
    if soc is None:
        icon(d,x,334,36,8,color)
    else:
        # Match the firmware battery outline and native five-column fill.
        for j in range(9):
            for i in range(9):
                lit = (1<=i<=7) if j in (2,6) else (3<=j<=5 and
                      (i in (1,7) or (i==8 and j==4) or (2<=i<=6 and i-2<(5*soc+50)//100)))
                if lit:
                    dot(d,x+1+4*i,335+4*j,2,color)
    d.text((x+48,352),label,font=f,fill=color,anchor='lm')
    if charging:
        icon(d,x+48+label_w+4,341,22,3,GOLD)
    for i,c in enumerate(SESSION_DEMO):
        x, y = 48+i*66,392
        for u in range(9,45,8):
            d.line((x+u,y+1,x+min(u+4,44),y+1),fill=c,width=2)
            d.line((x+u,y+46,x+min(u+4,44),y+46),fill=c,width=2)
        for v in range(9,39,8):
            d.line((x+1,y+v,x+1,y+min(v+4,38)),fill=c,width=2)
            d.line((x+52,y+v,x+52,y+min(v+4,38)),fill=c,width=2)
        for cx,cy,angle in ((9,9,180),(44,9,270),(44,38,0),(9,38,90)):
            for off in (0,45):
                d.arc((x+cx-8,y+cy-8,x+cx+8,y+cy+8),angle+off,angle+off+22,fill=c,width=2)
        text(d,(x+12,y+6,29,35),str(i+1),5,c)


def render_locked(codex, sample, at, power=BATTERY_DEMOS['normal']):
    """One static lock screen, with a shared reset column for both providers."""
    im = Image.new('RGB', (W,W), '#000000')
    d = ImageDraw.Draw(im)
    clock = datetime.fromtimestamp(at,SH).strftime('%H:%M')
    text(d,(40,28,400,102),clock,12,'#d18c37')
    battery_badge(d,*power)

    def heading(y, name, color):
        text(d,(42,y,120,31),name,4,color,'left')

    def row(y, tag, bp, end):
        quota, reset, known = lock_window(bp,end,at)
        text(d,(42,y,65,48),tag,4,'#96a4af','left')
        text(d,(112,y,175,48),quota,5,level(known),'right')
        text(d,(303,y,135,48),reset,4,CYAN if known is not None else MUTED,'right')

    heading(157,'CODEX',INK)
    icon(d,410,158,28,4,CYAN)
    bucket = codex['buckets'][0]
    weekly = next((v for v in bucket['windows'] if v and v.get('duration_minutes') == 10080),{})
    row(194,'7D',weekly.get('remaining_bp'),weekly.get('reset_epoch'))
    d.line((42,262,437,262),fill='#29353d',width=1)
    heading(281,'AGY',BLUE)
    row(320,'5H',*agy_bucket(sample,'gemini-5h',at))
    row(381,'7D',*agy_bucket(sample,'gemini-weekly',at))
    return im


def render_lock_follow(codex, sample, at, provider, power=BATTERY_DEMOS['normal'], agy_group='gemini'):
    """Legacy clock/large quota/countdown hierarchy, scoped to one provider."""
    im = Image.new('RGB',(W,W),'#000000')
    d = ImageDraw.Draw(im)
    clock = datetime.fromtimestamp(at,SH).strftime('%H:%M')
    text(d,(120,64,240,64),clock,8,'#d18c37')

    def countdown(x, y, w, pitch, reset, known):
        color = CYAN if known is not None else MUTED
        p = min(pitch, (w-32)//(len(reset)*6-1))
        width = (len(reset)*6-1)*p
        left = x+(w-28-width)//2
        icon(d,left,y+9,22,4,color)
        text(d,(left+28,y,width,40),reset,p,color)

    if provider == 'codex':
        text(d,(60,128,360,32),'CODEX',4,INK)
        bucket = codex['buckets'][0]
        windows = [lock_window(v.get('remaining_bp'),v.get('reset_epoch'),at) for v in bucket['windows'] if v]
        quota = ' '.join(win[0] for win in windows) or '--'
        reset = ' '.join(win[1] for win in windows) or '--'
        known = next((win[2] for win in windows if win[2] is not None),None)
        text(d,(40,162,400,90),quota,12,level(known))
        countdown(40,262,400,6,reset,known)
    elif provider == 'agy':
        claude = agy_group == 'claude'
        text(d,(60,137,360,38),'CLAUDE' if claude else 'AGY',5,BLUE)
        d.line((239,195,239,307),fill='#29353d',width=1)
        prefix = '3p' if claude else 'gemini'
        for x, tag, key in ((22,'5H','5h'),(250,'7D','weekly')):
            quota, reset, known = lock_window(*agy_bucket(sample,prefix+'-'+key,at),at)
            text(d,(x,193,208,32),tag,4,'#96a4af')
            text(d,(x,227,208,50),quota,6,level(known))
            countdown(x,281,208,4,reset,known)
    else:
        raise ValueError('unsupported lock provider')
    legacy_footer(d,*power)
    return im


def write_lock_simulator(out, frame_names, stamp):
    assets = {key:'data:image/png;base64,'+base64.b64encode((out/name).read_bytes()).decode('ascii')
              for key,name in frame_names.items()}
    html = '''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mosaico Beacon · Lock modes</title>
<style>
:root{color-scheme:dark}body{margin:0;padding:20px;background:#141a20;color:#e9edf2;font:15px system-ui;display:grid;justify-items:center}
main{width:min(100%,480px)}figure{margin:0}#screen{position:relative;aspect-ratio:1;border:1px solid #303a44;background:#000}
img{display:block;width:100%;height:auto}button{font:inherit;color:inherit;cursor:pointer}button:disabled{opacity:.4;cursor:default}
button:focus-visible{outline:2px solid #95d0f9;outline-offset:2px} .hit{position:absolute;top:11.46%;height:9.38%;border:0;background:transparent}
#codex{left:68.75%;width:14.375%}#agy{left:83.125%;width:12.5%}
#drawer{position:absolute;inset:13.33% 4.17% 2.92%;background:#080b10;border:1px solid #2a3742;border-radius:14px;padding:5%;box-sizing:border-box}
h1{margin:0;color:#68c9d6;font-size:clamp(13px,4vw,22px);font-weight:500}fieldset{border:0;padding:0;margin:1.5em 0 0}
legend{color:#c5d1db;padding:0 0 .75em;font-size:clamp(11px,3vw,16px)} .choices,.actions{display:flex;gap:8px}
.choices button,.actions button{border:1px solid #364653;border-radius:8px;background:#161f27;padding:.64em .95em;font-size:clamp(11px,3.5vw,15px)}
.choices button{flex:1}.choices button[aria-pressed=true]{border-color:#68c9d6;background:#143037;color:#9de5ed}
.actions{margin:12px 0;justify-content:flex-end;flex-wrap:wrap}#caption{padding:.2em;color:#acb8c3}
.status-demo{color:#a7b4bf;margin-right:auto;align-self:center}.status-demo select{font:inherit;padding:.35em}
</style>
<main><figure><div id="screen"><img id="frame" width="480" height="480" alt="">
<button class="hit" id="codex" aria-label="Codex" aria-pressed="true"></button><button class="hit" id="agy" aria-label="AGY" aria-pressed="false"></button>
<section id="drawer" aria-label="TIMEOUT 设置预览" hidden><h1>TIMEOUT</h1><fieldset><legend>LOCK VIEW</legend>
<div class="choices"><button id="dual" aria-pressed="true">DUAL</button><button id="follow" aria-pressed="false">FOLLOW</button></div>
</fieldset></section></div></figure>
<div class="actions"><label class="status-demo">模拟电量 <select id="power" disabled>
<option value="normal">78%</option><option value="low">12% 低电</option>
<option value="charging">52% 充电</option><option value="unknown">未知</option></select></label>
<button id="settings" aria-expanded="false" aria-controls="drawer">设置</button><button id="function">模拟锁屏</button></div>
<p id="caption" aria-live="polite"></p></main>
<script>
const frames=ASSETS, stamp=STAMP, byId=id=>document.getElementById(id), key='mosaico-beacon-lock-view-v1';
let mode='dual', provider='codex', lockedProvider='codex', state='awake', power='normal';
try{if(localStorage.getItem(key)==='follow')mode='follow';}catch(e){}
const alt={codex:'Codex 额度页',agy:'AGY 额度页',lockDual:'双订阅锁屏',lockCodex:'Codex 跟随锁屏',lockAgy:'AGY 跟随锁屏'};
function draw(){
  const awake=state==='awake', settings=state==='settings', locked=state==='locked';
  const which=!locked?provider:mode==='dual'?'lockDual':lockedProvider==='agy'?'lockAgy':'lockCodex';
  byId('frame').src=frames[locked?which+'-'+power:which];byId('frame').alt=alt[which];byId('frame').setAttribute('aria-hidden',String(settings));
  byId('power').disabled=!locked;
  for(const name of ['codex','agy']){byId(name).hidden=!awake;byId(name).setAttribute('aria-pressed',String(provider===name));}
  byId('drawer').hidden=!settings;byId('settings').disabled=locked;byId('settings').setAttribute('aria-expanded',String(settings));
  byId('settings').textContent=settings?'返回':'设置';byId('function').disabled=settings;
  byId('function').textContent=locked?'模拟唤醒':'模拟锁屏';
  for(const name of ['dual','follow'])byId(name).setAttribute('aria-pressed',String(mode===name));
  byId('caption').textContent=(settings?'锁屏样式':alt[which])+' · '+stamp+(locked?'；电量与会话为模拟数据':'');
}
for(const name of ['codex','agy'])byId(name).onclick=()=>{if(state==='awake'){provider=name;draw();}};
for(const name of ['dual','follow'])byId(name).onclick=()=>{if(state==='settings'){mode=name;try{localStorage.setItem(key,name);}catch(e){}draw();}};
byId('settings').onclick=()=>{if(state!=='locked'){state=state==='settings'?'awake':'settings';draw();}};
byId('function').onclick=()=>{if(state==='awake'){lockedProvider=provider;state='locked';draw();}else if(state==='locked'){state='awake';draw();}};
byId('power').onchange=()=>{if(state==='locked'&&['normal','low','charging','unknown'].includes(byId('power').value)){power=byId('power').value;draw();}};
draw();</script>'''
    (out/'mosaico-lock-modes.html').write_text(html.replace('ASSETS',json.dumps(assets)).replace('STAMP',json.dumps(stamp)),encoding='utf-8')


def export_lock_modes(codex, agy, at, out, agy_group):
    def frames(power):
        return {'lockDual':render_locked(codex,agy,at,power),
                'lockCodex':render_lock_follow(codex,agy,at,'codex',power),
                'lockAgy':render_lock_follow(codex,agy,at,'agy',power,agy_group)}
    title = {'lockDual':'DUAL', 'lockCodex':'FOLLOW / CODEX',
             'lockAgy':'FOLLOW / '+('CLAUDE' if agy_group=='claude' else 'AGY')}
    sheet = Image.new('RGB',(1488,528),'#151c23')
    draw = ImageDraw.Draw(sheet)
    names = {}
    for name,power in BATTERY_DEMOS.items():
        for i,(key,im) in enumerate(frames(power).items()):
            identifier=f'{key}-{name}'
            names[identifier] = f'{identifier}.png'
            im.save(out/names[identifier],optimize=True)
            if name=='normal':
                x=8+i*496
                sheet.paste(im,(x,36))
                draw.text((x+8,7),title[key],fill=INK,font=font(17),anchor='lt')
    sheet.save(out/'mosaico-lock-modes.png',optimize=True)
    for key in ('codex','agy'):
        names[key]=f'awake-{key}.png'
        render(codex,agy,at,key,agy_group).save(out/names[key],optimize=True)
    stamp = datetime.fromtimestamp(at,SH).strftime('%m-%d %H:%M:%S')
    write_lock_simulator(out,names,f'真实快照定格于 {stamp}（北京时间）')


def write_interactive(out, names, stamps):
    images = {key: 'data:image/png;base64,' + base64.b64encode((out/name).read_bytes()).decode('ascii')
              for key,name in names.items()}
    html = '''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mosaico Beacon · Quota preview</title>
<style>body{margin:0;background:#141a20;color:#dde5eb;font:15px system-ui;display:grid;justify-items:center;padding:20px}
main{width:min(100%,480px)}figure{margin:0}#screen{position:relative;aspect-ratio:1;border:1px solid #303a44;background:#000}
img{display:block;width:100%;height:auto}button{position:absolute;top:11.46%;height:9.38%;border:0;background:transparent;cursor:pointer}
button:focus-visible{outline:2px solid #8dcefa;outline-offset:-2px;border-radius:8px}#codex{left:68.75%;width:14.375%}#agy{left:83.125%;width:12.5%}
figcaption{padding:.9em .2em;color:#a7b2bc}</style>
<main><figure><div id="screen"><img id="frame" width="480" height="480" alt="">
<button id="codex" aria-label="Codex" aria-pressed="false"></button><button id="agy" aria-label="AGY" aria-pressed="true"></button>
</div><figcaption id="stamp" aria-live="polite"></figcaption></figure></main>
<script>const assets=IMAGES, stamps=STAMPS, frame=document.getElementById('frame'), caption=document.getElementById('stamp');
function view(name){frame.src=assets[name];frame.alt=name==='agy'?'Gemini 5h / 7d':'Codex';caption.textContent=stamps[name];
for(const k of Object.keys(assets))document.getElementById(k).setAttribute('aria-pressed',String(k===name));}
for(const k of Object.keys(assets))document.getElementById(k).onclick=()=>view(k);view('agy');</script>'''
    (out/'mosaico-quota-simulator.html').write_text(html.replace('IMAGES',json.dumps(images)).replace('STAMPS',json.dumps(stamps)),encoding='utf-8')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--codex',type=Path,required=True)
    p.add_argument('--agy',type=Path,required=True)
    p.add_argument('--at',type=int,required=True,help='freeze screen in Unix seconds; countdowns do not pretend to be live')
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--agy-group',choices=('gemini','claude'),default='gemini',help='select the Awake/FOLLOW group')
    output = p.add_mutually_exclusive_group()
    output.add_argument('--lock-only',action='store_true',help='export the dual-provider lock screen only')
    output.add_argument('--lock-modes',action='store_true',help='export both lock layouts and the interactive settings preview')
    args=p.parse_args()
    codex=json.loads(args.codex.read_text(encoding='utf-8'))
    events=[json.loads(row) for row in args.agy.read_text(encoding='utf-8').splitlines() if row]
    agy=next(row for row in reversed(events) if row.get('model_response_seen') and row.get('quota_present'))
    assert codex.get('available') is True and codex['buckets'][0]['id']=='codex'
    assert max(codex['captured_epoch'],agy['observed_epoch']) <= args.at
    if args.agy_group=='claude' and all(agy_bucket(agy,'3p-'+key,args.at)[0] is None for key in ('5h','weekly')):
        p.error('Claude is not selectable without at least one live Claude window')
    args.out.mkdir(parents=True,exist_ok=True)
    if args.lock_modes:
        export_lock_modes(codex,agy,args.at,args.out,args.agy_group)
        return
    render_locked(codex,agy,args.at).save(args.out/'mosaico-lockscreen.png',optimize=True)
    if args.lock_only:
        return
    names={key:f'mosaico-{key}.png' for key in ('codex','agy')}
    frames={k:render(codex,agy,args.at,k,args.agy_group) for k in names}
    for key,im in frames.items():
        im.save(args.out/names[key],optimize=True)
    panel=Image.new('RGB',(1004,528),'#151c23')
    draw=ImageDraw.Draw(panel)
    for x,k in ((14,'codex'),(510,'agy')):
        panel.paste(frames[k],(x,36))
        draw.text((x+8,7), 'CODEX' if k=='codex' else 'AGY / '+args.agy_group.upper(),fill=INK,font=font(17),anchor='lt')
    panel.save(args.out/'mosaico-quota-comparison.png',optimize=True)
    def fmt(epoch):return datetime.fromtimestamp(epoch,SH).strftime('%m-%d %H:%M:%S')
    write_interactive(args.out,names,{key:f'真实快照 · {fmt(when)} ｜ 模拟器定格 {fmt(args.at)}（北京时间）' for key,when in [('codex',codex['captured_epoch']),('agy',agy['observed_epoch'])]})
    print(f'Preview at {fmt(args.at)}: Gemini {agy_bucket(agy,"gemini-5h",args.at)} / {agy_bucket(agy,"gemini-weekly",args.at)}')


if __name__=='__main__':
    main()
