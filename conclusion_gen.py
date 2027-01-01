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
        d = pg.evaluate("""()=>{const g=id=>{const e=document.getElementById(id);
          return e?e.innerText.trim():null};
          return {verdict:g('verdict-bar'),band:g('today-fit-band'),items:g('today-fit-items'),
                  chips:g('today-fit-chips'),full:document.body.innerText};}""")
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
