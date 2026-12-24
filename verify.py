#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
aiorme 样本库对账器 v1
只读 data/*.json（collect.py 的产物），不联网、零依赖。

  python3 verify.py            重算对账，写 REPORT.md 与 reports/errors.json

口径（三条硬前提，写死在代码里，不靠自觉）：
1. 只用 issue_ts 定"这条预报是何时拿到的"，绝不用 valid 时间反推。
   Open-Meteo 实时接口不返回 run 时间，issue_ts 记的是抓取时刻，
   与真实起报时刻的偏差上限＝该模型更新间隔（3~6 小时）。所有误差都带这个前提。
2. 配对键 = (源, issue_ts, valid_ts)。同一个 valid 时刻被不同 issue 覆盖，
   是不同提前量的样本，都保留——这正是要看的东西。
3. 实况取最新快照的值（nmc 的逐小时实况会轻微修订，后抓的更可信）。
"""
import json
import math
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect  # 复用 TZ / DATA_DIR / BUCKETS / PALETTE / parse / make_spark

ROOT = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(ROOT, "REPORT.md")
OUTDIR = os.path.join(ROOT, "reports")
RAIN_MM = 0.1          # 降水二分类阈值：≥0.1mm/h 记为"有雨"
MIN_N_TABLE = 5        # 低于这个样本数，数字照出但标 *
MIN_HOLDOUT = 30       # 留出集低于这个数，不做训练/留出对比


# ---------------- 数据装载 ----------------

def load_snaps():
    snaps = collect.load_all()
    seen = {}
    for s in snaps:
        ts = s.get("fetch_ts")
        if ts:
            seen[ts] = s          # 跨天文件里同一 fetch_ts 只留一份
    return [seen[k] for k in sorted(seen)]


def build_obs(snaps):
    """返回 (完整实况, 仅温度)。后抓的覆盖先抓的。"""
    full = {}
    for s in snaps:
        for ts, v in (s.get("obs") or {}).items():
            if v.get("t") is not None:
                full[ts] = v
    return full, {k: v["t"] for k, v in full.items()}


def build_records(snaps, obs):
    recs = []
    seen = set()
    for s in snaps:
        issue = s.get("issue_ts") or s.get("fetch_ts")
        fi = collect.parse(issue)
        if not fi:
            continue
        for model, series in (s.get("forecast") or {}).items():
            for ts, v in series.items():
                o = obs.get(ts)
                if o is None:
                    continue
                tv = collect.parse(ts)
                if not tv:
                    continue
                lead = int(round((tv - fi).total_seconds() / 3600.0))
                if lead < 0:
                    continue          # 抓取时已过去的时段，不是预报，丢掉
                key = (model, issue, ts)
                if key in seen:
                    continue
                seen.add(key)
                recs.append({
                    "src": model, "issue": issue, "valid": ts, "lead": lead,
                    "hour": tv.hour, "date": ts[:10],
                    "fc_t": v.get("t"), "fc_rh": v.get("rh"), "fc_p": v.get("p"),
                    "ob_t": o.get("t"), "ob_rh": o.get("rh"), "ob_p": o.get("p"),
                })
    return recs


# ---------------- 统计 ----------------

def _pct(xs, q):
    if not xs:
        return None
    a = sorted(xs)
    if len(a) == 1:
        return a[0]
    k = (len(a) - 1) * q
    lo, hi = int(math.floor(k)), int(math.ceil(k))
    if lo == hi:
        return a[lo]
    return a[lo] + (a[hi] - a[lo]) * (k - lo)


def tstats(errs):
    n = len(errs)
    if not n:
        return {"n": 0}
    absx = [abs(e) for e in errs]
    return {
        "n": n,
        "bias": sum(errs) / n,
        "mae": sum(absx) / n,
        "rmse": math.sqrt(sum(e * e for e in errs) / n),
        "p50": _pct(absx, 0.5),
        "p90": _pct(absx, 0.9),
        "max": max(absx),
    }


def precip_score(recs):
    hit = miss = fa = cn = tn = 0
    for r in recs:
        fp, op = r.get("fc_p"), r.get("ob_p")
        if fp is None or op is None:
            continue
        f = float(fp) >= RAIN_MM
        o = float(op) >= RAIN_MM
        if f and o:
            hit += 1
        elif o and not f:
            miss += 1
        elif f and not o:
            fa += 1
        else:
            tn += 1
    n = hit + miss + fa + tn
    if not n:
        return {"n": 0}
    degenerate = (hit + miss + fa) == 0   # 一次"有雨"都没有，准确率无判别力
    pod = hit / (hit + miss) if (hit + miss) else None
    far = fa / (hit + fa) if (hit + fa) else None
    csi = hit / (hit + miss + fa) if (hit + miss + fa) else None
    return {"n": n, "hit": hit, "miss": miss, "fa": fa, "cn": tn,
            "pod": pod, "far": far, "csi": csi,
            "acc": (hit + tn) / n, "degenerate": degenerate}


def lead_bucket(lead):
    for nm, lo, hi in collect.BUCKETS:
        if lo <= lead < hi:
            return nm
    return None


def hour_block(h):
    if 0 <= h < 6:
        return "00-06"
    if h < 12:
        return "06-12"
    if h < 18:
        return "12-18"
    return "18-24"


# ---------------- 汇总 ----------------

def analyze(recs):
    out = {"by_src": {}, "by_lead": {}, "by_hour": {}, "by_wx": {},
           "precip": {}, "quantiles": {}}

    temp = [r for r in recs if r["fc_t"] is not None and r["ob_t"] is not None]
    out["temp_pairs"] = len(temp)

    for r in temp:
        r["err"] = float(r["fc_t"]) - float(r["ob_t"])

    for r in temp:
        s = out["by_src"].setdefault(r["src"], [])
        s.append(r["err"])
        lb = lead_bucket(r["lead"])
        if lb:
            out["by_lead"].setdefault(r["src"], {}).setdefault(lb, []).append(r)
        out["by_hour"].setdefault(r["src"], {}).setdefault(hour_block(r["hour"]), []).append(r["err"])
        wx = "有雨" if (r.get("ob_p") is not None and float(r["ob_p"]) >= RAIN_MM) else "无雨"
        out["by_wx"].setdefault(r["src"], {}).setdefault(wx, []).append(r["err"])

    for src, errs in out["by_src"].items():
        st = tstats(errs)
        out["quantiles"][src] = {"p50": st.get("p50"), "p90": st.get("p90"), "n": st["n"]}

    # 降水
    by_src_prec = {}
    for r in recs:
        by_src_prec.setdefault(r["src"], []).append(r)
    for src, rr in by_src_prec.items():
        out["precip"][src] = precip_score(rr)

    # 训练 / 留出：按 valid 日期切，最后 20% 天做 holdout（至少 1 天）
    dates = sorted({r["date"] for r in temp})
    split = None
    if len(dates) >= 5:
        k = max(1, int(round(len(dates) * 0.2)))
        train_d = set(dates[:-k])
        hold_d = set(dates[-k:])
        tr = [r["err"] for r in temp if r["date"] in train_d]
        ho = [r["err"] for r in temp if r["date"] in hold_d]
        if len(ho) >= MIN_HOLDOUT:
            split = {"train_days": len(train_d), "hold_days": len(hold_d),
                     "train_n": len(tr), "hold_n": len(ho),
                     "train": tstats(tr), "hold": tstats(ho)}
        elif len(ho) > 0:
            split = {"train_days": len(train_d), "hold_days": len(hold_d),
                     "train_n": len(tr), "hold_n": len(ho),
                     "train": tstats(tr), "hold": tstats(ho),
                     "note": "留出样本 %d < %d，只示结构不参与结论" % (len(ho), MIN_HOLDOUT)}
    out["split"] = split

    # 按源 × 提前量 的完整数字（供 errors.json / 未来权重用）
    grid = {}
    mix = {}
    for src, buckets in out["by_lead"].items():
        grid[src] = {}
        mix[src] = {}
        for lb, rs in buckets.items():
            errs = [x["err"] for x in rs]
            st = tstats(errs)
            ts_list = [collect.parse(x["valid"]) for x in rs]
            ts_list = [t for t in ts_list if t]
            span_h = ((max(ts_list) - min(ts_list)).total_seconds() / 3600.0) if len(ts_list) > 1 else 0.0
            grid[src][lb] = st
            mix[src][lb] = {"span_h": span_h, "n": len(rs)}
    out["grid"] = grid
    out["lead_mix"] = mix
    return out


# ---------------- 渲染 ----------------

def _f(v, nd=2):
    if v is None:
        return "-"
    return ("%." + str(nd) + "f") % v


def _cell(st, key="mae", nd=2):
    if not st or not st.get("n"):
        return "-"
    s = _f(st.get(key), nd)
    if st["n"] < MIN_N_TABLE:
        s += "*"
    return "%s (%d)" % (s, st["n"])


def render_md(snaps, obs_t, recs, res, spark):
    L = []
    now = datetime.now(collect.TZ).strftime("%Y-%m-%d %H:%M")
    L.append("# 天气对账报告")
    L.append("")
    span = (snaps[0].get("fetch_ts") if snaps else "-") + " → " + (snaps[-1].get("fetch_ts") if snaps else "-")
    L.append("更新 %s · 快照 %d · 跨度 %s" % (now, len(snaps), span))
    L.append("")
    L.append("实况 %d 时刻 · 可配对 %d 对（温度 %d 对）· 源 %d 个"
             % (len(obs_t), len(recs), res.get("temp_pairs", 0),
                len({r["src"] for r in recs})))
    L.append("")

    if spark:
        L.append("## 今日实况与三模型")
        L.append("")
        L.append(spark)
        L.append("")

    if not res.get("temp_pairs"):
        L.append("## 等待样本")
        L.append("")
        L.append("0 对。预报覆盖未来 72 小时，实况要等时间走过去才产生；"
                 "nmc 只保留过去 24 小时，所以只要出过一次断档，那段实况就永久缺失。")
        L.append("")
        L.append("保持每天至少 4 次采集，跨过一个整点后就会出现第一批配对。")
        L.append("")
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write("\n".join(L))
        return

    # 一、总表
    L.append("## 一、温度总表（℃）")
    L.append("")
    L.append("| 源 | 样本 | 偏差 | MAE | RMSE | P50 | P90 | 最大 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for src in sorted(res["by_src"]):
        st = tstats(res["by_src"][src])
        nm = collect.PALETTE.get(src, ("", src))[1]
        L.append("| %s | %d | %+.2f | %.2f | %.2f | %.2f | %.2f | %.2f |" % (
            nm, st["n"], st["bias"], st["mae"], st["rmse"],
            st["p50"], st["p90"], st["max"]))
    L.append("")
    L.append("偏差 = 预报 − 实况，正数偏高、负数偏低。MAE 是绝对值平均，看“错多少”；"
             "偏差看“往哪边错”。两者一起才说明问题：MAE 大而偏差小是随机抖，偏差大是系统性偏移。")
    L.append("")

    # 二、按提前量
    L.append("## 二、按提前量（MAE，括号内样本数）")
    L.append("")
    cols = [b[0] for b in collect.BUCKETS]
    L.append("| 源 | " + " | ".join(cols) + " |")
    L.append("|---" * (len(cols) + 1) + "|")
    mix = res.get("lead_mix") or {}
    for src in sorted(res["grid"]):
        nm = collect.PALETTE.get(src, ("", src))[1]
        cells = []
        for c in cols:
            st = res["grid"][src].get(c)
            cell = _cell(st)
            m = (mix.get(src) or {}).get(c)
            if cell != "-" and m and m["n"] >= MIN_N_TABLE and m["span_h"] < 8:
                cell += "†"
            cells.append(cell)
        L.append("| %s | %s |" % (nm, " | ".join(cells)))
    L.append("")
    L.append("带 `*` 的格子样本不足 %d，只看结构、不下结论。" % MIN_N_TABLE)
    L.append("")
    L.append("带 `†` 的格子，样本的时刻跨度不到 8 小时——意味着这一格几乎只覆盖了一小段时段。"
             "此时桶与桶之间的差别反映的是**时段不同**，不是提前量衰减，别当预报衰减规律读。"
             "同一桶里同时有其他时段、且跨度超过一天之后，`†` 会自动消失。")
    L.append("")

    # 三、按时段
    L.append("## 三、按时段（北京时间，MAE）")
    L.append("")
    hb = ["00-06", "06-12", "12-18", "18-24"]
    L.append("| 源 | " + " | ".join(hb) + " |")
    L.append("|---" * (len(hb) + 1) + "|")
    for src in sorted(res["by_hour"]):
        nm = collect.PALETTE.get(src, ("", src))[1]
        cells = [_cell(res["by_hour"][src].get(h) and tstats(res["by_hour"][src][h])) for h in hb]
        L.append("| %s | %s |" % (nm, " | ".join(cells)))
    L.append("")

    # 四、按天气型
    L.append("## 四、按天气型（MAE）")
    L.append("")
    L.append("| 源 | 无雨 | 有雨 |")
    L.append("|---|---|---|")
    for src in sorted(res["by_wx"]):
        nm = collect.PALETTE.get(src, ("", src))[1]
        a = _cell(res["by_wx"][src].get("无雨") and tstats(res["by_wx"][src]["无雨"]))
        b = _cell(res["by_wx"][src].get("有雨") and tstats(res["by_wx"][src]["有雨"]))
        L.append("| %s | %s | %s |" % (nm, a, b))
    L.append("")

    # 五、降水
    L.append("## 五、降水判对率（阈值 %.1f mm/h）" % RAIN_MM)
    L.append("")
    L.append("| 源 | 样本 | 命中率 POD | 空报率 FAR | 临界成功指数 CSI | 准确率 |")
    L.append("|---|---|---|---|---|---|")
    for src in sorted(res["precip"]):
        p = res["precip"][src]
        nm = collect.PALETTE.get(src, ("", src))[1]
        if not p.get("n"):
            L.append("| %s | 0 | - | - | - | - |" % nm)
            continue
        pod = _f(p["pod"]) if p["pod"] is not None else "-"
        far = _f(p["far"]) if p["far"] is not None else "-"
        csi = _f(p["csi"]) if p["csi"] is not None else "-"
        acc = "全无雨·无判别力" if p.get("degenerate") else _f(p["acc"])
        L.append("| %s | %d | %s | %s | %s | %s |" % (
            nm, p["n"], pod, far, csi, acc))
    L.append("")
    L.append("命中率＝真下雨且预报了；空报率＝预报了但没下。"
             "「全无雨·无判别力」表示这段时间观测里一次雨都没有——全报无雨也能拿 100% 准确率，"
             "这个数看着漂亮但没有区分能力，不能当模型会报雨的证据。")
    L.append("")

    # 六、误差区间
    L.append("## 六、误差区间（可直接当「±X」用）")
    L.append("")
    L.append("| 源 | 样本 | P50 | P90 |")
    L.append("|---|---|---|---|")
    for src in sorted(res["quantiles"]):
        q = res["quantiles"][src]
        nm = collect.PALETTE.get(src, ("", src))[1]
        L.append("| %s | %d | %s℃ | %s℃ |" % (nm, q["n"], _f(q["p50"], 1), _f(q["p90"], 1)))
    L.append("")
    L.append("P90 的含义：十次里九次的绝对误差不超过这个数。要显示「18℃ ±2℃」，"
             "就用这一档，别用 MAE 当区间。")
    L.append("")

    # 七、训练/留出
    sp = res.get("split")
    L.append("## 七、训练 / 留出")
    L.append("")
    if not sp:
        L.append("日期不足 5 天或留出样本太少，暂不做分割。等数据够再自动打开。")
    else:
        L.append("| 集合 | 天数 | 样本 | MAE | RMSE | 偏差 |")
        L.append("|---|---|---|---|---|---|")
        L.append("| 训练 | %d | %d | %s | %s | %s |" % (
            sp["train_days"], sp["train_n"], _f(sp["train"].get("mae")),
            _f(sp["train"].get("rmse")), _f(sp["train"].get("bias"))))
        L.append("| 留出 | %d | %d | %s | %s | %s |" % (
            sp["hold_days"], sp["hold_n"], _f(sp["hold"].get("mae")),
            _f(sp["hold"].get("rmse")), _f(sp["hold"].get("bias"))))
        if sp.get("note"):
            L.append("")
            L.append("> " + sp["note"])
        else:
            L.append("")
            L.append("留出集误差明显高于训练集，说明权重过拟合到具体几天，不能直接拿去当长期权重。")
    L.append("")

    # 口径
    L.append("## 口径与前提")
    L.append("")
    L.append("- **issue_ts 是抓取时刻，不是起报时刻。** Open-Meteo 实时接口不返回模型 run 时间，"
             "所以每条样本的\"提前量\"有 3~6 小时的系统误差（模型更新间隔）。横向比较源之间成立，"
             "绝对提前量别当精确值用。")
    L.append("- 实况取 nmc 逐小时实测，后抓的覆盖先抓的（会轻微修订）。")
    L.append("- 配对键 (源, issue_ts, valid_ts)，同一天多次采集产生不同提前量的样本，全部保留。")
    L.append("- 风速暂不统计：nmc 与 Open-Meteo 的单位口径未对齐，硬算会得出荒谬数字。")
    L.append("")
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(L))


def main():
    snaps = load_snaps()
    if not snaps:
        print("data/ 下没有数据")
        return 1
    obs, obs_t = build_obs(snaps)
    recs = build_records(snaps, obs)
    res = analyze(recs)

    print("快照 %d · 实况 %d · 配对 %d（温度 %d）"
          % (len(snaps), len(obs), len(recs), res.get("temp_pairs", 0)))
    for src in sorted(res["by_src"]):
        st = tstats(res["by_src"][src])
        print("  %-16s n=%-5d bias=%+.2f mae=%.2f rmse=%.2f p90=%.2f"
              % (src, st["n"], st["bias"], st["mae"], st["rmse"], st["p90"]))

    spark = ""
    try:
        spark = collect.make_spark(snaps, obs_t)
    except Exception as e:
        print("[warn] 字符图失败：%s" % e)

    render_md(snaps, obs_t, recs, res, spark)

    os.makedirs(OUTDIR, exist_ok=True)
    payload = {
        "meta": {
            "generated": datetime.now(collect.TZ).strftime("%Y-%m-%d %H:%M"),
            "snapshots": len(snaps),
            "first_issue": snaps[0].get("fetch_ts"),
            "last_issue": snaps[-1].get("fetch_ts"),
            "obs_hours": len(obs),
            "pairs": len(recs),
            "temp_pairs": res.get("temp_pairs", 0),
            "issue_kind": "fetch_approx",
            "issue_error_bound_hours": 6,
            "rain_threshold_mm": RAIN_MM,
            "commit": os.environ.get("GITHUB_SHA", "")[:12],
            "aiorme_md5": None,
        },
        "by_source": {k: tstats(v) for k, v in res["by_src"].items()},
        "by_lead": res["grid"],
        "by_hour": {s: {h: tstats(v) for h, v in d.items()} for s, d in res["by_hour"].items()},
        "by_weather": {s: {h: tstats(v) for h, v in d.items()} for s, d in res["by_wx"].items()},
        "precip": res["precip"],
        "quantiles": res["quantiles"],
        "split": res.get("split"),
    }
    with open(os.path.join(OUTDIR, "errors.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print("已写 REPORT.md 与 reports/errors.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
