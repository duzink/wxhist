#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""衣库/皮温云端合并：只增不丢。

1. 旧文件里有的天，新包没有 -> 保留，绝不清空
2. 同一天两边都有：新包 at 更新且这天层数 >= 旧包 -> 整条用新包；
   否则（补传旧包 / 新包这天残缺）-> 取并集，旧的独有层保留
3. 显式删除：new.del 里的 d|<date>|<role> 或 d|<date>|* 优先于 1、2
4. custom 按 id 并集，同 id 用新包
5. base/note/fit/sockAdd/del 按 key 并集，同 key 用新包
6. skin 按 date 并集，同 date 用新包
"""


def _layers(d):
    if not isinstance(d, dict):
        return 0
    return sum(1 for k in d if not str(k).startswith('_'))


def _dels_of(new):
    out = set()
    d = new.get('del') if isinstance(new, dict) else {}
    if not isinstance(d, dict):
        return out
    for k in d:
        s = str(k)
        if not s.startswith('d|'):
            continue
        p = s.split('|')
        if len(p) >= 3 and p[1] and p[2]:
            out.add((p[1], p[2]))
    return out


def _apply_dels(day, dels, dk):
    for (d_, role) in dels:
        if d_ != dk:
            continue
        if role == '*':
            day.pop(dk, None)
        elif isinstance(day.get(dk), dict):
            day[dk].pop(role, None)
            if not day[dk]:
                day.pop(dk, None)


def merge_ward(old, new):
    if not isinstance(old, dict):
        old = {}
    if not isinstance(new, dict):
        return old
    out = {}
    out.update(old)
    for k, v in new.items():
        if k in ('day', 'custom'):
            continue
        out[k] = v

    od = old.get('day') if isinstance(old.get('day'), dict) else {}
    nd = new.get('day') if isinstance(new.get('day'), dict) else {}
    newer = str(new.get('at') or '') >= str(old.get('at') or '')
    dels = _dels_of(new)

    day = {k: (dict(v) if isinstance(v, dict) else v) for k, v in od.items()}
    for k in list(day.keys()):
        _apply_dels(day, dels, k)

    for k, v in nd.items():
        if k not in day:
            day[k] = v
        elif newer and _layers(v) >= _layers(day[k]):
            day[k] = v
        else:
            m = dict(day[k]) if isinstance(day[k], dict) else {}
            if isinstance(v, dict):
                m.update(v)
            day[k] = m
        _apply_dels(day, dels, k)

    if newer:
        out['at'] = new.get('at') or out.get('at')
    out['day'] = day

    oc = old.get('custom') if isinstance(old.get('custom'), dict) else {}
    nc = new.get('custom') if isinstance(new.get('custom'), dict) else {}
    custom = {}
    for role in set(list(oc.keys()) + list(nc.keys())):
        lst = []
        seen = {}
        for src in (oc.get(role) or [], nc.get(role) or []):
            for it in (src or []):
                if not isinstance(it, dict):
                    continue
                iid = it.get('id')
                if not iid:
                    lst.append(it)
                    continue
                if iid in seen:
                    lst[seen[iid]] = it
                else:
                    seen[iid] = len(lst)
                    lst.append(it)
        custom[role] = lst
    if custom:
        out['custom'] = custom

    for f in ('base', 'note', 'fit', 'sockAdd', 'del'):
        a = old.get(f) if isinstance(old.get(f), dict) else {}
        b = new.get(f) if isinstance(new.get(f), dict) else {}
        if a or b:
            m = dict(a)
            m.update(b)
            out[f] = m
    return out


def merge_skin(old, new):
    orec = old.get('rec') if isinstance(old.get('rec'), list) else (old.get('items') if isinstance(old.get('items'), list) else [])
    nrec = new.get('rec') if isinstance(new.get('rec'), list) else (new.get('items') if isinstance(new.get('items'), list) else [])
    by = {}
    for x in orec:
        if isinstance(x, dict) and x.get('date'):
            by[x['date']] = x
    for x in nrec:
        if isinstance(x, dict) and x.get('date'):
            by[x['date']] = x
    res = dict(old)
    res.update({k: v for k, v in new.items() if k not in ('rec', 'items')})
    merged = [by[k] for k in sorted(by.keys())]
    # 前端只读 items，历史上这里只写 rec，导致新样本永远进不了 items（12-25 卡了两小时）
    res['rec'] = merged
    res['items'] = merged
    return res
