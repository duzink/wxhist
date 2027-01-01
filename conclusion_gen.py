#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aiorme 结论落盘：打开线上页面 -> 点击开始推演 -> 抓渲染结果 -> 写 conclusion.json"""
import json, re, sys, time, pathlib, datetime
from playwright.sync_api import sync_playwright

URL = "https://duzink.github.io/wxhist/aiorme.html"
CHROME = "/opt/vm/preinstall/ms-playwright/chromium-1169/chrome-linux/chrome"
if not pathlib.Path(CHROME).exists():
    CHROME = None
ROOT = pathlib.Path(__file__).resolve().parent
WARD_CANDIDATES = [ROOT / "data/x7q2m9vk/wardrobe.json", pathlib.Path("/tmp/mock/wardrobe.json")]
WARD = next((w for w in WARD_CANDIDATES if w.exists()), WARD_CANDIDATES[1])
KEY_CFG = (__import__("os").environ.get("AIORME_CFG") or "").strip()

def main():
    ward_txt = WARD.read_text(encoding="utf-8") if WARD.exists() else None
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROME, headless=True,
                              args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = b.new_context(viewport={"width": 390, "height": 844}, locale="zh-CN")
        inject = ""
        if KEY_CFG:
            _p = KEY_CFG.split("|")
            kmap = {"wcn": _p[1].strip() if len(_p) > 1 else "",
                    "cy": _p[2].strip() if len(_p) > 2 else "",
                    "hf": _p[3].strip() if len(_p) > 3 else ""}
            inject = "".join(
                "try{localStorage.setItem('aiorme.key.%s',%s);}catch(e){}" % (k, json.dumps(v))
                for k, v in kmap.items() if v)
            print("[key] 注入:", {k: ("有" if v else "无") for k, v in kmap.items()})
        else:
            print("[key] 未提供 AIORME_CFG，按无 key 降级跑")
        if inject:
            ctx.add_init_script(inject)
        if ward_txt:
            ctx.add_init_script(
                "try{localStorage.setItem('aiorme_ward_pick_v1',%s);}catch(e){}"
                % json.dumps(ward_txt))
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)[:120]))
        pg.goto(URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(2)
        btn = pg.query_selector("text=开始推演")
        clicked = bool(btn)
        if btn:
            btn.click()
        ok = False
        try:
            pg.wait_for_function(
                "()=>{const v=document.getElementById('verdict-bar');"
                "return v&&v.innerText&&v.innerText.trim().length>3;}", timeout=60000)
            ok = True
        except Exception:
            pass
        time.sleep(2)
        try:
            pg.evaluate("()=>{window.scrollTo(0, document.body.scrollHeight);}")
            time.sleep(1.5)
            pg.evaluate("()=>{window.scrollTo(0, 0);}")
            time.sleep(0.8)
        except Exception:
            pass
        for _ in range(2):
            if pg.evaluate("()=>document.body.innerText.indexOf('明日穿什么')>=0"):
                break
            time.sleep(1.5)
        d = pg.evaluate("""()=>{const g=id=>{const e=document.getElementById(id);
          return e?e.innerText.trim():null};
          return {verdict:g('verdict-bar'),band:g('today-fit-band'),items:g('today-fit-items'),
                  chips:g('today-fit-chips'),full:document.body.innerText,
                  tc:document.body.textContent};}""")
        ver = pg.evaluate("()=>{try{return (typeof BUILD_VER!=='undefined')?String(BUILD_VER):null}catch(e){return null}}")
        b.close()

    full = (d.get("full") or "").replace("\u00a0", " ")
    lines = [x.strip() for x in full.split("\n") if x.strip()]

    def block_after(label, limit=1):
        """取 label 之后连续的非空行"""
        for i, ln in enumerate(lines):
            if ln == label or ln.startswith(label):
                return lines[i:i + 1 + limit]
        return []

    # 源状态：形如 3/6 站网实况·met·OM偏
    src = next((ln for ln in lines if ("站网实况" in ln or "·met·" in ln or "·OM" in ln)), None)
    prog = next((ln for ln in lines if re.match(r"^\d+/\d+\s·\s", ln)), None)
    cache = next((ln for ln in lines if "缓存" in ln), None)
    warn = next((ln for ln in lines if "官方预警" in ln), None)

    # 今天 / 明天 两条
    def daypick(tag, stops=("明天",), take=3):
        for i, ln in enumerate(lines):
            if ln.startswith(tag):
                seg = []
                for j in range(i, min(i + take + 1, len(lines))):
                    if j > i and any(lines[j].startswith(s) for s in stops):
                        break
                    seg.append(lines[j])
                return " · ".join(seg[:take])
        return None

    today = daypick("今天", stops=("明天",), take=3)
    tomorrow = daypick("明天", stops=("实况", "今日穿搭", "穿搭"), take=3)

    items = [x.strip() for x in (d.get("items") or "").split("\n") if x.strip()]

    # ---- 实况（温度/湿度/风/降水） ----
    now = {}
    now_line = next((ln for ln in lines if ln.startswith("实况") and "降水" in ln), None)
    if now_line:
        for key, pat in (("temp", r"实况\s*([-\d.]+℃)"), ("feels", r"体感\s*([-\d.]+℃)"),
                         ("humidity", r"湿度\s*(\d+%)"), ("wind", r"风\s*([^·]+)"),
                         ("precip_mm", r"降水\s*([\d.]+)\s*mm")):
            m = re.search(pat, now_line)
            if m:
                now[key] = m.group(1).strip()
    rain_flag = next((ln for ln in lines if ln.strip() in ("实况 无雨", "实况 有雨")), None)
    if rain_flag:
        now["rain"] = "无雨" if "无雨" in rain_flag else "有雨"

    # ---- 今日天气：白天 x / 夜间 y · 降水 z mm ----
    sky_line = next((ln for ln in lines if ln.startswith("今天：白天")), None)
    fusion_line = next((ln for ln in lines if "融合" in ln and "℃" in ln), None)
    fusion_range = None
    if fusion_line:
        m = re.search(r"([-\d.]+\s*[–-]\s*[-\d.]+℃)", fusion_line)
        fusion_range = m.group(1).replace(" ", "") if m else fusion_line

    weather = {
        "sky": sky_line,
        "fusion_range": fusion_range,
    }

    # ---- 明日详情：页面上有“明日穿什么”完整区块 ----
    tmr = {"date": None, "sky": None, "humidity": None, "wind": None, "cloud": None,
           "band": None, "coldest_feel": None, "day_feel": None, "temp": None,
           "vs_today": None, "windchill": None, "page_suggest": None, "page_suggest_note": None}
    i0 = next((i for i, ln in enumerate(lines) if "明日穿什么" in ln), None)
    tc_src = (d.get("tc") or "")
    if i0 is None and "明日穿什么" in tc_src:
        _p = tc_src.find("明日穿什么")
        blob_t = tc_src[_p:_p + 700]
        tmr["raw_block"] = blob_t
        for pat, key in ((r"(\d{2}-\d{2})", "date"),
                         (r"白天([^，。;]{2,6})/\s*夜间\s*([^，。;]{2,6})", None)):
            pass
        m = re.search(r"白\s*天\s*([^/／]{2,8})[/／]\s*夜\s*间\s*([^·。;]{2,8})", blob_t)
        if m:
            tmr["sky"] = "白天 %s / 夜间 %s" % (m.group(1).strip(), m.group(2).strip())
        m = re.search(r"湿度\s*(\d+\s*%)", blob_t)
        if m:
            tmr["humidity"] = m.group(1).replace(" ", "")
        m = re.search(r"([北南东西]\s*\d+(?:\.\d+)?\s*km/h)", blob_t)
        if m:
            tmr["wind"] = m.group(1)
        m = re.search(r"云量\s*(\d+\s*%)", blob_t)
        if m:
            tmr["cloud"] = "云量 " + m.group(1).replace(" ", "")
        m = re.search(r"(严寒|寒冷|微寒|舒适|偏热|炎热)\s*·\s*([<>≤≥]?\s*-?\d+(?:\.\d+)?\s*℃)", blob_t)
        if m:
            tmr["band"] = "%s · %s 档" % (m.group(1), m.group(2).replace(" ", ""))
            tmr["band_token"] = m.group(2).replace(" ", "")
        m = re.search(r"出门时段最冷体感\s*(-?\d+(?:\.\d+)?)\s*℃\s*（?([\d:]{2,5})?）?", blob_t)
        if m:
            tmr["coldest_feel"] = m.group(1) + "℃" + ("（%s）" % m.group(2) if m.group(2) else "")
        m = re.search(r"日间\s*(-?\d+(?:\.\d+)?)\s*℃", blob_t)
        if m:
            tmr["day_feel"] = m.group(1) + "℃"
        m = re.search(r"气温\s*(-?\d+(?:\.\d+)?)\s*℃[^。]{0,20}", blob_t)
        if m:
            tmr["vs_today"] = m.group(0).strip()
            tmr["temp"] = m.group(1) + "℃"
        m = re.search(r"(已选\s*\d+/\d+[^。]{0,30}|建议[:：][^。]{0,60})", blob_t)
        if m:
            tmr["page_suggest"] = m.group(1).strip()
        m = re.search(r"迎风保守体感[^。]{0,30}", blob_t)
        if m:
            tmr["windchill"] = m.group(0).strip()
        rb = tmr.get("raw_block") or ""
        ms = re.search(r"中层\s*\|\s*([^|]+?)\s*\|\s*→\s*([^|]+?)\s*\|", rb)
        if ms:
            tmr["middle_swap"] = {"from": ms.group(1).strip(), "to": ms.group(2).strip()}
    print("[dbg] 明日区块索引:", i0, "| 含‘明日’行数:", sum(1 for x in lines if "明日" in x))
    if i0 is not None:
        for ln in lines[i0:i0 + 24]:
            if re.match(r"^\d{2}-\d{2}$", ln) and not tmr["date"]:
                tmr["date"] = ln
            if "白天" in ln and "夜间" in ln:
                tmr["sky"] = ln.split("·")[0].strip()
                m = re.search(r"湿度\s*(\d+\s*%)", ln)
                tmr["humidity"] = m.group(1).replace(" ", "") if m else None
            if "km/h" in ln and "云量" in ln:
                tmr["wind"] = ln.split("·")[0].strip()
                parts = [x.strip() for x in ln.split("·")]
                if len(parts) > 1:
                    tmr["cloud"] = next((x for x in parts if "云量" in x), None)
            if ln.endswith("档") and "·" in ln and not tmr["band"]:
                tmr["band"] = ln
            pass
            if "较 01-01" in ln or "较 01-02" in ln:
                tmr["vs_today"] = ln
                m = re.search(r"气温\s*([-−]?[\d.]+℃)", ln)
                if m:
                    tmr["temp"] = m.group(1)
            if "迎风保守体感" in ln:
                tmr["windchill"] = ln

        blob = "\n".join(lines[i0:i0 + 32])
        tmr["raw_block"] = blob.replace("\n", " | ")
        m = re.search(r"出门时段最冷体感\s*([-−]?[\d.]+\s*℃\s*（?[\d:]*）?)", blob)
        if m:
            tmr["coldest_feel"] = m.group(1).replace(" ", "")
        m2 = re.search(r"日间\s*([-−]?[\d.]+\s*℃)", blob)
        if m2:
            tmr["day_feel"] = m2.group(1).replace(" ", "")
        m3 = re.search(r"建议[:：]\s*(.+?)。", blob, re.S)
        m5 = re.search(r"已选\s*(\d+/\d+)\s*·\s*([^\n]+)", blob)
        if m5:
            tmr["page_suggest"] = ("已选 %s · %s" % (m5.group(1), m5.group(2))).strip()
            tmr["page_suggest_note"] = "页面按今日已选件数判断，给出加厚建议"
        elif m3:
            tmr["page_suggest"] = m3.group(1).replace("\n", "").strip()
            tmr["page_suggest_note"] = "明天还没点选，页面只给打底+中层的建议"
        m4 = re.search(r"气温\s*([-−]?[\d.]+\s*℃)", blob)
        if m4:
            tmr["temp"] = m4.group(1).replace(" ", "")

    # ---- 明日清单：页面仅出今日清单，同档才可沿用 ----
    def _tt(x):
        m = re.search(r"([<>≤≥]?\s*\d+(?:\.\d+)?\s*℃)", x or "")
        return m.group(1).replace(" ", "") if m else None
    t_today = _tt(d.get("band"))
    t_tom = _tt(tomorrow)
    same_band = bool(t_today and t_tom and t_today == t_tom)
    outfit_tomorrow = {
        "band_token": t_tom,
        "same_band_as_today": same_band,
        "available": same_band,
        "outfit": items if same_band else None,
        "note": ("明日与今日同档，清单沿用今日这套" if same_band
                 else "明日与今日不同档，页面未提供明日清单，需等明日生成后再看"),
    }

    if i0 is not None and not tmr.get("raw_block"):
        tmr["raw_block"] = " | ".join(lines[i0:i0 + 40])
    # 统一从 raw_block 解析「中层替换」
    if not tmr.get("middle_swap"):
        _rb = tmr.get("raw_block") or ""
        _ms = re.search(r"中层\s*\|\s*([^|]+?)\s*\|\s*→\s*([^|]+?)\s*\|", _rb)
        if _ms:
            tmr["middle_swap"] = {"from": _ms.group(1).strip(), "to": _ms.group(2).strip()}

    out = {
        "generated_at": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds"),
        "source_url": URL,
        "build_ver": ver,
        "render_ok": ok,
        "clicked": clicked,
        "verdict": d.get("verdict"),
        "band": d.get("band"),
        "src_status": src,
        "req_progress": prog,
        "cache": cache,
        "warning": warn,
        "today_line": today,
        "tomorrow_line": tomorrow,
        "now": now,
        "weather": weather,
        "rain_now": ("有雨" if (now.get("rain") == "有雨") else ("无雨" if now.get("rain") == "无雨" else None)),
        "tomorrow": tmr,
        "outfit_tomorrow": outfit_tomorrow,
        "outfit": items,
        "page_errors": errs[:3],
        "note": "由无头浏览器真实渲染线上页面后抓取；key 来自 AIORME_CFG，衣库来自 data/x7q2m9vk/wardrobe.json",
    }
    out_dir = ROOT / "data" if (ROOT / "data").is_dir() else ROOT
    p_out = out_dir / "conclusion.json"
    p_out.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print("\n写出:", p_out, len(p_out.read_bytes()), "字节")
    return 0 if ok else 2

if __name__ == "__main__":
    sys.exit(main())
