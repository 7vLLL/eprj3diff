#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eprj3diff —— 嘉立创EDA 专业版 .eprj3 文件夹工程的语义解析与变更对比工具（原型 v0）

设计约束（来自真实工程实测，非推测）：
1. 源文件是「一条记录一行」，行格式：  <shell JSON>||<payload JSON>|
   外壳与载荷以 '||' 分隔，行尾以 '|' 结束。
2. 载荷**允许为空**（真实工程里存在 `{"type":"ATTR",...}|||` 形态），解析器必须容忍。
3. 一个 .esch2 是**多文档**文件：每段以 DOCHEAD 开始，docType 可为 SYMBOL / FOOTPRINT /
   DEVICE / SCH_PAGE / BLOB。只有 SCH_PAGE 段才是图页实际内容。
4. COMPONENT 的 attrs 里 Devices / DeviceName / Footprints 等是「逐键 JSON 字符串」，
   即值本身是序列化后的 JSON 文本，需要二次解码。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Iterator


# ---------------------------------------------------------------- 记录解析

@dataclass
class Record:
    rtype: str
    ticket: int | None
    rid: str | None
    payload: dict[str, Any]
    raw: str
    lineno: int


def parse_line(line: str, lineno: int = 0) -> Record | None:
    """解析一行记录。容错优先：坏行返回 None 而不是抛异常。"""
    s = line.strip()
    if not s:
        return None

    # 行尾的 '|' 是终止符，去掉（只去一个，载荷内部可能含 '|'）
    if s.endswith("|"):
        s = s[:-1]

    if "||" not in s:
        return None

    shell_txt, payload_txt = s.split("||", 1)

    try:
        shell = json.loads(shell_txt)
    except json.JSONDecodeError:
        return None

    payload: dict[str, Any] = {}
    if payload_txt.strip():
        try:
            payload = json.loads(payload_txt)
        except json.JSONDecodeError:
            payload = {"__parse_error__": payload_txt[:200]}
        if not isinstance(payload, dict):
            payload = {"__value__": payload}

    return Record(
        rtype=str(shell.get("type", "")),
        ticket=shell.get("ticket"),
        rid=shell.get("id"),
        payload=payload,
        raw=line.rstrip("\n"),
        lineno=lineno,
    )


def iter_records(path: str, stats: dict[str, Any] | None = None) -> Iterator[Record]:
    """逐行产出记录。

    stats 非空时，把无法解析的非空行计入 BadLines，而不是静默丢弃——
    静默丢行会让统计结果看着正常、实际少算了图元，属于最难发现的错误。
    """
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh, 1):
            rec = parse_line(line, i)
            if rec is not None:
                yield rec
            elif stats is not None and line.strip():
                stats["bad_lines"] = stats.get("bad_lines", 0) + 1
                if len(stats.setdefault("bad_samples", [])) < 3:
                    stats["bad_samples"].append({"file": path, "line": i,
                                                 "text": line.strip()[:120]})


def decode_nested(value: Any) -> Any:
    """COMPONENT.attrs 里 DeviceName / Devices / Footprints 等是逐键 JSON 字符串。"""
    if isinstance(value, str):
        t = value.strip()
        if t[:1] in "{[":
            try:
                return json.loads(t)
            except json.JSONDecodeError:
                return value
    return value


# ---------------------------------------------------------------- 文档模型

@dataclass
class Document:
    doc_type: str
    uuid: str
    records: list[Record] = field(default_factory=list)


@dataclass
class Component:
    cid: str
    document_uuid: str
    part_id: str = ""
    device_name: str = ""
    device_uuid: str = ""
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    mirror: bool = False
    designator: str = ""
    attrs: dict[str, str] = field(default_factory=dict)

    def is_title_block(self) -> bool:
        """图框符号（Drawing-Symbol_A4 之类）不是设计器件，统计时应与器件分开。

        判据为器件名前缀，属经验规则：图框符号由客户端按固定命名生成，
        用户放置的真实器件不会以该前缀命名。
        """
        return self.device_name.startswith("Drawing-Symbol")

    def key(self) -> str:
        """展示用标识：优先位号，其次器件名，最后退化为图元 id。

        注意：这里**不用位置**做标识——位置变化恰恰是要检测的变更项，
        把它写进键会让「移动」被误判成「删除 + 新增」。
        """
        if self.designator:
            return f"designator:{self.designator}"
        if self.device_name:
            return f"{self.device_name}#{self.cid}"
        return f"comp:{self.cid}"


def split_documents(records: list[Record]) -> list[Document]:
    docs: list[Document] = []
    cur: Document | None = None
    for rec in records:
        if rec.rtype == "DOCHEAD":
            cur = Document(
                doc_type=str(rec.payload.get("docType", "")),
                uuid=str(rec.payload.get("uuid", "")),
            )
            docs.append(cur)
            continue
        if cur is None:
            cur = Document(doc_type="UNKNOWN", uuid="")
            docs.append(cur)
        cur.records.append(rec)
    return docs


def _extract_components(path: str, stats: dict[str, Any] | None = None) -> tuple[list[Component], dict[str, int]]:
    """抽取器件。返回 (器件列表, 各记录类型计数)。

    位号来源：ATTR 记录（key=Designator）。真实工程里 ATTR 载荷可能为空，
    此时该 ATTR 不携带信息，解析器跳过而不是崩。
    """
    records = list(iter_records(path, stats))
    counts: dict[str, int] = {}
    for r in records:
        counts[r.rtype] = counts.get(r.rtype, 0) + 1

    docs = split_documents(records)

    components: dict[str, Component] = {}
    # ATTR 归并：载荷里若同时有 parentId / key / value，则挂到对应器件上
    pending_attrs: list[Record] = []

    for doc in docs:
        for rec in doc.records:
            if rec.rtype == "COMPONENT":
                p = rec.payload
                # 删除器件会在盘上留下「空壳」COMPONENT（同 id，但 partId/x/y 全缺失）。
                # 不剔除它会把「删除」误判成「移动到原点」。
                if not p.get("partId") and p.get("x") is None and p.get("y") is None:
                    continue

                attrs_raw = p.get("attrs") or {}
                dev = decode_nested(attrs_raw.get("Devices"))
                dev_name = decode_nested(attrs_raw.get("DeviceName"))
                name = ""
                dev_uuid = ""
                if isinstance(dev_name, dict):
                    name = str(dev_name.get("name") or "")
                    dev_uuid = str(dev_name.get("uuid") or "")
                elif isinstance(dev, list) and dev:
                    first = dev[0] if isinstance(dev[0], dict) else {}
                    name = str(first.get("name") or "")
                    dev_uuid = str(first.get("uuid") or "")

                part_id = str(p.get("partId") or "")
                # 真实工程里 DeviceName 常为 null，器件身份落在 partId（形如 "RES2K3*3*1MM.1"）。
                # 去掉子部件后缀 .N 作为器件名，比留空更可读。
                if not name and part_id:
                    name = part_id.rsplit(".", 1)[0] if "." in part_id else part_id

                comp = Component(
                    cid=str(rec.rid),
                    document_uuid=doc.uuid,
                    part_id=part_id,
                    device_name=name,
                    device_uuid=dev_uuid,
                    x=float(p.get("x") or 0),
                    y=float(p.get("y") or 0),
                    rotation=float(p.get("rotation") or 0),
                    mirror=bool(p.get("isMirror") or False),
                )
                components[comp.cid] = comp
            elif rec.rtype == "ATTR":
                pending_attrs.append(rec)

    for rec in pending_attrs:
        p = rec.payload
        parent = p.get("parentId") or p.get("componentId") or p.get("parent")
        comp = components.get(str(parent)) if parent is not None else None
        if comp is None:
            continue
        k = p.get("key")
        v = p.get("value")
        if k is None:
            continue
        comp.attrs[str(k)] = "" if v is None else str(v)
        if str(k).lower() in ("designator", "reference", "位号"):
            # 未标注的器件该值为 null，必须落成空串；直接 str() 会写出字符串 "None"
            comp.designator = "" if v is None else str(v)

    return list(components.values()), counts


def load_project(root: str) -> dict[str, Any]:
    """读一个 .eprj3 工程目录，返回 {相对路径: 记录类型计数} 与器件表。

    issues 记录解析过程中的数据完整性问题（无法解析的行数及样本），
    调用方必须把它展示出来，否则用户会以为结果是完整的。
    """
    if not os.path.isdir(root):
        raise NotADirectoryError(f"不是可读的工程目录：{root}")

    index_path = None
    for name in os.listdir(root):
        if name.endswith(".eprj3"):
            index_path = os.path.join(root, name)
            break

    index: dict[str, Any] = {}
    if index_path:
        try:
            with open(index_path, "r", encoding="utf-8") as fh:
                index = json.load(fh)
        except (json.JSONDecodeError, OSError):
            index = {}

    sources: dict[str, dict[str, int]] = {}
    components: list[Component] = []
    frames: list[Component] = []
    nets: dict[str, dict[str, int]] = {}
    wires: list[Segment] = []
    issues: dict[str, Any] = {"bad_lines": 0, "bad_samples": []}

    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            if not fn.endswith((".esch2", ".epcb2", ".epan2")):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace("\\", "/")
            comps, counts = _extract_components(full, issues)
            sources[rel] = counts
            for c in comps:
                (frames if c.is_title_block() else components).append(c)
            for name, stat in extract_nets(full).items():
                bucket = nets.setdefault(name, {"标签数": 0})
                bucket["标签数"] += stat["标签数"]
            wires.extend(extract_wires(full))

    return {"root": root, "index": index, "sources": sources,
            "components": components, "frames": frames,
            "nets": nets, "wires": wires, "issues": issues}


# ---------------------------------------------------------------- 对比

@dataclass
class Change:
    kind: str      # added / removed / moved / modified
    entity: str    # 器件 / 网络 …
    key: str
    detail: str


def _align(a: list[Component], b: list[Component]) -> tuple[list[tuple[Component, Component]], list[Component], list[Component]]:
    """实体对齐。三层策略，先严后松：

    1. 图元 id（cid）：.eprj3 里 id 是图元的稳定身份，同一工程的两个版本之间保持不变，
       这是唯一能正确识别「移动」的键；
    2. 位号：跨工程比较（两份独立导出）时 id 不通用，退化为位号匹配；
    3. 剩余部分按新增 / 删除处理。
    """
    pairs: list[tuple[Component, Component]] = []
    rest_a = list(a)
    rest_b = list(b)

    # 第 1 层：cid
    a_by_id = {c.cid: c for c in rest_a}
    matched_a_ids, matched_b = set(), []
    for c in rest_b:
        hit = a_by_id.get(c.cid)
        if hit is not None:
            pairs.append((hit, c))
            matched_a_ids.add(hit.cid)
            matched_b.append(c.cid)
    rest_a = [c for c in rest_a if c.cid not in matched_a_ids]
    rest_b = [c for c in rest_b if c.cid not in set(matched_b)]

    # 第 2 层：位号（仅当两侧位号都非空且唯一时才认）
    def uniq_by_desig(items: list[Component]) -> dict[str, Component]:
        seen: dict[str, Component] = {}
        dup: set[str] = set()
        for c in items:
            if not c.designator:
                continue
            if c.designator in seen:
                dup.add(c.designator)
            seen[c.designator] = c
        return {k: v for k, v in seen.items() if k not in dup}

    da, db = uniq_by_desig(rest_a), uniq_by_desig(rest_b)
    for desig in da.keys() & db.keys():
        pairs.append((da[desig], db[desig]))
        rest_a = [c for c in rest_a if c is not da[desig]]
        rest_b = [c for c in rest_b if c is not db[desig]]

    return pairs, rest_a, rest_b


def diff_components(a: list[Component], b: list[Component]) -> list[Change]:
    changes: list[Change] = []
    pairs, only_a, only_b = _align(a, b)

    for c in only_b:
        changes.append(Change("added", "器件", c.key(),
                              f"新增 {c.device_name or '未命名器件'} @({c.x},{c.y})"))
    for c in only_a:
        changes.append(Change("removed", "器件", c.key(),
                              f"删除 {c.device_name or '未命名器件'}"))

    for old, new in pairs:
        k = new.key()
        if old.designator != new.designator:
            changes.append(Change("modified", "位号", k,
                                  f"{old.designator or '(未标注)'} → {new.designator or '(未标注)'}"))
        if (old.x, old.y) != (new.x, new.y):
            changes.append(Change("moved", "器件", k,
                                  f"位置 ({old.x},{old.y}) → ({new.x},{new.y})"))
        if old.rotation != new.rotation:
            changes.append(Change("modified", "器件", k,
                                  f"旋转 {old.rotation}° → {new.rotation}°"))
        if old.mirror != new.mirror:
            changes.append(Change("modified", "器件", k,
                                  f"镜像 {old.mirror} → {new.mirror}"))
        if (old.device_uuid or old.device_name) != (new.device_uuid or new.device_name):
            changes.append(Change("modified", "器件", k,
                                  f"器件 {old.device_name or old.device_uuid} → {new.device_name or new.device_uuid}"))
        for ak in old.attrs.keys() & new.attrs.keys():
            if ak.lower() in ("designator", "reference", "位号"):
                continue  # 位号已在上面单独报告，避免重复计入
            if old.attrs[ak] != new.attrs[ak]:
                changes.append(Change("modified", "属性", k,
                                      f"{ak}: {old.attrs[ak]!r} → {new.attrs[ak]!r}"))
    return changes


# ---------------------------------------------------------------- 网络层

# 网络名的可能承载键。规范里 NETLABEL / PORT / WIRE 各有自己的字段名，
# 这里做并集匹配，避免因单一键名漏取导致「网络消失」的假阴性。
_NET_NAME_KEYS = ("net", "netName", "name", "text")
# 实测结论：WIRE 记录的载荷只有 zIndex，**导线几何不在 WIRE 上**，而在 LINE 记录里
# （LINE 的 lineGroup 字段指向所属 WIRE 的 id）。同理 WIRE 也不携带网络名，
# 网络名只能来自 NETLABEL / PORT 这类标签图元。早期版本误把 WIRE 当网络载体，已修正。
_NET_SEG_TYPES: tuple[str, ...] = ()
_NET_LABEL_TYPES = ("NETLABEL", "PORT", "NET_FLAG")


def _net_name_of(payload: dict[str, Any], rtype: str = "") -> str:
    """取记录承载的网络名。

    真机形态（JLCEDA Pro 4.1.78 实测）：网络名不是独立图元，而是挂在导线上的
    ATTR 记录——{"key":"NET","value":"VCC","parentId":"<WIRE 的 id>"}。
    之前只认 payload 里的 net/netName/name/text，在真实工程上恒为空，
    导致网络层静默漏报为「0 个」。
    """
    if rtype == "ATTR" and str(payload.get("key") or "").strip().upper() == "NET":
        v = payload.get("value")
        return str(v).strip() if v else ""
    for k in _NET_NAME_KEYS:
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def extract_nets(path: str) -> dict[str, dict[str, int]]:
    """抽取网络标签统计：{网络名: {"标签数": n}}。

    两类来源：
    1. 挂在本文件某条 WIRE 上的 ATTR(key="NET")，parentId 指向该 WIRE；
    2. NETLABEL / PORT 一类独立标签图元（保留对旧格式的兼容）。
    WIRE 本身的载荷不含网络名（只有 zIndex），LINE 也没有。
    """
    nets: dict[str, dict[str, int]] = {}
    for doc in split_documents(list(iter_records(path))):
        if doc.doc_type not in ("SCH_PAGE", "PCB"):
            continue
        wire_ids = {str(r.rid) for r in doc.records if r.rtype == "WIRE" and r.rid}
        for rec in doc.records:
            name = ""
            if rec.rtype == "ATTR":
                p = rec.payload
                parent = str(p.get("parentId") or "")
                # 只认挂在导线上的 NET 属性，避免把器件上的同名属性算进来
                if parent and parent in wire_ids:
                    name = _net_name_of(p, "ATTR")
            elif rec.rtype in _NET_LABEL_TYPES:
                name = _net_name_of(rec.payload)
            if name:
                nets.setdefault(name, {"标签数": 0})["标签数"] += 1
    return nets


def diff_nets(a: dict[str, dict[str, int]], b: dict[str, dict[str, int]]) -> list[Change]:
    changes: list[Change] = []
    for name in b.keys() - a.keys():
        changes.append(Change("added", "网络", name, f"新增网络标签（{b[name]['标签数']} 处）"))
    for name in a.keys() - b.keys():
        changes.append(Change("removed", "网络", name, f"网络标签移除（原 {a[name]['标签数']} 处）"))
    for name in a.keys() & b.keys():
        sa, sb = a[name]["标签数"], b[name]["标签数"]
        if sa != sb:
            changes.append(Change("modified", "网络", name, f"标签数 {sa} → {sb}"))
    return changes


# ---------------------------------------------------------------- 导线几何层

Segment = tuple[float, float, float, float, str]


def extract_wires(path: str) -> list[Segment]:
    """抽取导线段：取 LINE 记录的四端点，lineGroup 指向所属 WIRE。

    只统计图页与 PCB 段；库文档（SYMBOL / FOOTPRINT）里的 LINE 属于符号内部绘制，
    不是用户画的导线，必须排除。
    """
    segs: list[Segment] = []
    for doc in split_documents(list(iter_records(path))):
        if doc.doc_type not in ("SCH_PAGE", "PCB"):
            continue
        for rec in doc.records:
            if rec.rtype != "LINE":
                continue
            p = rec.payload
            if not all(k in p for k in ("startX", "startY", "endX", "endY")):
                continue
            try:
                segs.append((
                    round(float(p["startX"]), 2), round(float(p["startY"]), 2),
                    round(float(p["endX"]), 2), round(float(p["endY"]), 2),
                    str(p.get("lineGroup") or ""),
                ))
            except (TypeError, ValueError):
                continue
    return segs


def wire_length(segs: list[Segment]) -> float:
    import math
    return round(sum(math.hypot(s[2] - s[0], s[3] - s[1]) for s in segs), 2)


def diff_wires(a: list[Segment], b: list[Segment]) -> tuple[dict[str, Any], list[Change]]:
    """导线对比：段数与总长是主指标，端点差异按多重集合算增删。"""
    from collections import Counter

    ca, cb = Counter(a), Counter(b)
    added = sum((cb - ca).values())
    removed = sum((ca - cb).values())

    summary = {
        "段数": (len(a), len(b)),
        "总长": (wire_length(a), wire_length(b)),
        "新增段": added,
        "删除段": removed,
    }

    changes: list[Change] = []
    if added:
        changes.append(Change("added", "导线", "新增线段", f"{added} 段"))
    if removed:
        changes.append(Change("removed", "导线", "移除线段", f"{removed} 段"))

    # 段数变了而总长没变，说明导线被合并或拆分，电气拓扑通常没变。
    # 这条提示来自真机数据：删除落在导线上的器件后，客户端会把相邻线段合成一段。
    len_a, len_b = wire_length(a), wire_length(b)
    if len(a) != len(b) and abs(len_a - len_b) < 1e-6:
        changes.append(Change(
            "modified", "导线", "拓扑提示",
            f"段数 {len(a)} → {len(b)} 但总长不变（{len_a:g}），通常表示导线被合并或拆分，电气连接可能未改变"))
    return summary, changes



@dataclass
class DiffResult:
    components: list[Change]
    nets: list[Change]
    wires: list[Change]
    wire_summary: dict[str, Any]

    def total(self) -> int:
        return len(self.components) + len(self.nets) + len(self.wires)


def build_result(a: dict[str, Any], b: dict[str, Any]) -> DiffResult:
    wsum, wch = diff_wires(a.get("wires", []), b.get("wires", []))
    return DiffResult(
        components=diff_components(a["components"], b["components"]),
        nets=diff_nets(a.get("nets", {}), b.get("nets", {})),
        wires=wch,
        wire_summary=wsum,
    )


_KIND_ORDER = {"added": 0, "removed": 1, "moved": 2, "modified": 3}
_KIND_LABEL = {"added": "新增", "removed": "删除", "moved": "移动", "modified": "修改"}


def _names(a: dict[str, Any], b: dict[str, Any]) -> tuple[str, str]:
    return (os.path.basename(a["root"].rstrip("/\\")),
            os.path.basename(b["root"].rstrip("/\\")))


def render_report(a: dict[str, Any], b: dict[str, Any], res: DiffResult) -> str:
    name_a, name_b = _names(a, b)
    L: list[str] = [f"# 工程变更报告：{name_a} → {name_b}", ""]

    ws = res.wire_summary
    fa, fb = len(a.get("frames", [])), len(b.get("frames", []))
    frame_note_a = f"（另有图框符号 {fa} 个，已排除）" if fa else ""
    frame_note_b = f"（另有图框符号 {fb} 个，已排除）" if fb else ""
    L.append(f"- 基准：`{name_a}`　器件 {len(a['components'])} 个{frame_note_a}，导线 {ws['段数'][0]} 段，网络标签 {len(a.get('nets', {}))} 个")
    L.append(f"- 对照：`{name_b}`　器件 {len(b['components'])} 个{frame_note_b}，导线 {ws['段数'][1]} 段，网络标签 {len(b.get('nets', {}))} 个")
    L.append(f"- 变更条目：{res.total()}（器件 {len(res.components)}／网络 {len(res.nets)}／导线 {len(res.wires)}）")
    skipped = a["issues"]["bad_lines"] + b["issues"]["bad_lines"]
    if skipped:
        L.append(f"- 数据完整性：**跳过 {skipped} 行无法解析的记录**（基准 {a['issues']['bad_lines']} 行／对照 {b['issues']['bad_lines']} 行），下述结论不含这些行")
    else:
        L.append("- 数据完整性：全部记录解析成功，无跳过行")
    L.append("")

    if res.components:
        L += ["## 器件层", "", "| 类型 | 实体 | 对象 | 详情 |", "|---|---|---|---|"]
        for ch in sorted(res.components, key=lambda x: (_KIND_ORDER.get(x.kind, 9), x.key)):
            L.append(f"| {_KIND_LABEL.get(ch.kind, ch.kind)} | {ch.entity} | `{ch.key}` | {ch.detail} |")
        L.append("")

    if res.nets:
        L += ["## 网络标签层", "", "| 类型 | 对象 | 详情 |", "|---|---|---|"]
        for ch in sorted(res.nets, key=lambda x: (_KIND_ORDER.get(x.kind, 9), x.key)):
            L.append(f"| {_KIND_LABEL.get(ch.kind, ch.kind)} | `{ch.key}` | {ch.detail} |")
        L.append("")

    L += ["## 导线几何层", "", "| 指标 | 基准 | 对照 | 变化 |", "|---|---|---|---|"]
    for label, val in ws.items():
        if label in ("新增段", "删除段"):
            continue
        va, vb = val
        L.append(f"| {label} | {va} | {vb} | {vb - va:+g} |")
    if ws["新增段"]:
        L.append(f"| 新增线段 | — | — | {ws['新增段']} 段 |")
    if ws["删除段"]:
        L.append(f"| 移除线段 | — | — | {ws['删除段']} 段 |")
    L.append("")

    # 导线层的语义提示（例如段数变化但总长不变）必须显式渲染，
    # 否则它只算进变更计数、读者看不到解释。
    wire_notes = [c for c in res.wires if c.key == "拓扑提示"]
    if wire_notes:
        for ch in wire_notes:
            L.append(f"> **{ch.key}**：{ch.detail}")
        L.append("")

    if res.total() == 0 and not ws["新增段"] and not ws["删除段"]:
        L.append("两个版本在器件层、网络标签层、导线层均无差异。")
    return "\n".join(L)


_HTML_CSS = """
:root{--fg:#1a1a1a;--muted:#6b7280;--line:#e5e7eb;--bg:#ffffff;--soft:#f9fafb;
--add:#166534;--addbg:#dcfce7;--del:#991b1b;--delbg:#fee2e2;
--mod:#9a3412;--modbg:#ffedd5;--mov:#1e40af;--movbg:#dbeafe}
*{box-sizing:border-box}
body{margin:0;padding:40px 24px;background:var(--bg);color:var(--fg);
font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:920px;margin:0 auto}
h1{font-size:24px;margin:0 0 6px;letter-spacing:-.3px}
.sub{color:var(--muted);font-size:13px;margin-bottom:28px}
.warn{background:var(--modbg);color:var(--mod);border-left:3px solid #c2410c;
padding:10px 14px;font-size:13px;margin:-16px 0 28px}
.note{background:var(--soft);border-left:3px solid #94a3b8;padding:10px 14px;
font-size:13px;color:#334155;margin-top:14px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:32px}
.card{border:1px solid var(--line);border-radius:10px;padding:14px 16px;background:var(--soft)}
.card .k{color:var(--muted);font-size:12px;margin-bottom:4px}
.card .v{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}
.card .d{font-size:12px;color:var(--muted);margin-top:2px}
h2{font-size:16px;margin:34px 0 12px;padding-bottom:8px;border-bottom:1px solid var(--line)}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{text-align:left;color:var(--muted);font-weight:500;padding:8px 10px;border-bottom:1px solid var(--line)}
td{padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:none}
code{font:12.5px ui-monospace,SFMono-Regular,Consolas,monospace;background:var(--soft);
padding:1px 5px;border-radius:4px;color:#374151}
.tag{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;font-weight:600}
.t-added{color:var(--add);background:var(--addbg)}
.t-removed{color:var(--del);background:var(--delbg)}
.t-modified{color:var(--mod);background:var(--modbg)}
.t-moved{color:var(--mov);background:var(--movbg)}
.empty{color:var(--muted);padding:20px 0}
.wm{color:var(--muted);margin-top:40px;font-size:12px}
"""


def render_html(a: dict[str, Any], b: dict[str, Any], res: DiffResult) -> str:
    import html as H

    name_a, name_b = _names(a, b)
    ws = res.wire_summary
    esc = H.escape

    def tag(kind: str) -> str:
        return f'<span class="tag t-{kind}">{_KIND_LABEL.get(kind, kind)}</span>'

    parts: list[str] = [
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">",
        f"<title>工程变更报告 {esc(name_a)} → {esc(name_b)}</title>",
        f"<style>{_HTML_CSS}</style></head><body><div class=\"wrap\">",
        f"<h1>工程变更报告</h1>",
        f"<div class=\"sub\">{esc(name_a)} → {esc(name_b)}　·　共 {res.total()} 条变更</div>",
    ]

    _skipped = a["issues"]["bad_lines"] + b["issues"]["bad_lines"]
    if _skipped:
        parts.append(f'<div class="warn">数据完整性：跳过 {_skipped} 行无法解析的记录'
                     f'（基准 {a["issues"]["bad_lines"]} 行／对照 {b["issues"]["bad_lines"]} 行），以下结论不含这些行。</div>')

    parts.append('<div class="cards">')
    for label, val_a, val_b in (
        ("器件", len(a["components"]), len(b["components"])),
        ("导线段", ws["段数"][0], ws["段数"][1]),
        ("导线总长", ws["总长"][0], ws["总长"][1]),
        ("网络标签", len(a.get("nets", {})), len(b.get("nets", {}))),
    ):
        delta = val_b - val_a
        parts.append(
            '<div class="card"><div class="k">%s</div><div class="v">%s</div>'
            '<div class="d">基准 %s → 对照 %s（%+g）</div></div>'
            % (esc(label), f"{val_b}", f"{val_a}", f"{val_b}", delta)
        )
    parts.append("</div>")

    if res.components:
        parts.append("<h2>器件层</h2><table><thead><tr><th style=\"width:70px\">类型</th>"
                     "<th style=\"width:70px\">实体</th><th>对象</th><th>详情</th></tr></thead><tbody>")
        for ch in sorted(res.components, key=lambda x: (_KIND_ORDER.get(x.kind, 9), x.key)):
            parts.append(f"<tr><td>{tag(ch.kind)}</td><td>{esc(ch.entity)}</td>"
                         f"<td><code>{esc(ch.key)}</code></td><td>{esc(ch.detail)}</td></tr>")
        parts.append("</tbody></table>")

    if res.nets:
        parts.append("<h2>网络标签层</h2><table><thead><tr><th style=\"width:70px\">类型</th>"
                     "<th>对象</th><th>详情</th></tr></thead><tbody>")
        for ch in sorted(res.nets, key=lambda x: (_KIND_ORDER.get(x.kind, 9), x.key)):
            parts.append(f"<tr><td>{tag(ch.kind)}</td><td><code>{esc(ch.key)}</code></td>"
                         f"<td>{esc(ch.detail)}</td></tr>")
        parts.append("</tbody></table>")

    parts.append("<h2>导线几何层</h2><table><thead><tr><th>指标</th><th>基准</th><th>对照</th>"
                 "<th>变化</th></tr></thead><tbody>")
    for label, val in ws.items():
        if label in ("新增段", "删除段"):
            continue
        va, vb = val
        parts.append(f"<tr><td>{esc(label)}</td><td>{va}</td><td>{vb}</td><td>{vb - va:+g}</td></tr>")
    if ws["新增段"]:
        parts.append(f"<tr><td>新增线段</td><td>—</td><td>—</td><td>{ws['新增段']} 段</td></tr>")
    if ws["删除段"]:
        parts.append(f"<tr><td>移除线段</td><td>—</td><td>—</td><td>{ws['删除段']} 段</td></tr>")
    parts.append("</tbody></table>")

    _wire_notes = [c for c in res.wires if c.key == "拓扑提示"]
    for ch in _wire_notes:
        parts.append(f'<div class="note"><strong>{esc(ch.key)}</strong>：{esc(ch.detail)}</div>')

    if res.total() == 0 and not ws["新增段"] and not ws["删除段"]:
        parts.append('<div class="empty">两个版本在器件层、网络标签层、导线层均无差异。</div>')

    parts.append('<div class="wm">由 eprj3diff 生成　·　解析源：.eprj3 文件夹工程</div>')
    parts.append("</div></body></html>")
    return "\n".join(parts)


def _check_root(path: str, label: str = "工程目录") -> str | None:
    """校验入参是否为可读目录。返回错误说明，正常时返回 None。"""
    if not os.path.exists(path):
        return f"{label}不存在：{path}"
    if not os.path.isdir(path):
        return f"{label}不是文件夹：{path}（应指向 .eprj3 工程文件夹）"
    return None


def _warn_empty(proj: dict[str, Any], label: str) -> str | None:
    """没有任何源文件时返回错误说明——空目录静默输出「0 个器件」会误导用户。"""
    if proj["sources"]:
        return None
    return (f"{label}「{proj['root']}」里没有找到 .esch2 / .epcb2 / .epan2 文件。\n"
            "请确认指向的是嘉立创EDA专业版工程文件夹（内含 .eprj3 索引与 sch/ pcb/ 子目录）。")


def _print_issues(proj: dict[str, Any], label: str) -> None:
    """把解析过程中的坏行明确告知用户，而不是让结果看起来完整。"""
    bad = proj["issues"]["bad_lines"]
    if not bad:
        return
    print(f"警告：{label}有 {bad} 行记录无法解析，已跳过——统计结果可能不完整。", file=sys.stderr)
    for s in proj["issues"]["bad_samples"]:
        print(f"  {os.path.basename(s['file'])}:{s['line']}  {s['text']}", file=sys.stderr)


def cmd_analyze(root: str) -> int:
    err = _check_root(root)
    if err:
        print(f"错误：{err}", file=sys.stderr)
        return 2

    proj = load_project(root)
    empty = _warn_empty(proj, "工程目录")
    if empty:
        print(f"错误：{empty}", file=sys.stderr)
        return 3

    print(f"工程：{root}")
    fmt = proj["index"].get("format", "?")
    print(f"索引：format={fmt}  boards={len(proj['index'].get('boards', []))}")
    print("源文件：")
    for rel, counts in sorted(proj["sources"].items()):
        total = sum(counts.values())
        top = ", ".join(f"{k}×{v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])[:6])
        print(f"  {rel}  共 {total} 条  [{top}]")
    print(f"器件：{len(proj['components'])} 个")
    if proj.get("frames"):
        print(f"图框符号：{len(proj['frames'])} 个（不计入器件）")
    for c in proj["components"][:10]:
        print(f"  - key={c.key()}  device={c.device_name}  pos=({c.x},{c.y})  属性 {len(c.attrs)} 项")
    _print_issues(proj, "")
    return 0


def cmd_diff(root_a: str, root_b: str, out: str | None, html_out: str | None,
             fail_on_change: bool = False) -> int:
    for path, label in ((root_a, "基准版本"), (root_b, "对照版本")):
        err = _check_root(path, label)
        if err:
            print(f"错误：{err}", file=sys.stderr)
            return 2

    a = load_project(root_a)
    b = load_project(root_b)

    for proj, label in ((a, "基准版本"), (b, "对照版本")):
        empty = _warn_empty(proj, label)
        if empty:
            print(f"错误：{empty}", file=sys.stderr)
            return 3

    _print_issues(a, "基准版本")
    _print_issues(b, "对照版本")

    res = build_result(a, b)
    report = render_report(a, b, res)

    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(report + "\n")
        print(f"Markdown 报告：{out}")
    else:
        print(report)

    if html_out:
        with open(html_out, "w", encoding="utf-8") as fh:
            fh.write(render_html(a, b, res))
        print(f"HTML 报告：{html_out}")

    print(f"合计 {res.total()} 条变更（器件 {len(res.components)}／网络 {len(res.nets)}／导线 {len(res.wires)}）")
    if fail_on_change and res.total() > 0:
        print("--fail-on-change 已启用且存在变更，返回退出码 4。", file=sys.stderr)
        return 4
    return 0


_USAGE = """用法：
  eprj3diff analyze <工程目录>
  eprj3diff diff <旧版本目录> <新版本目录> [-o 报告.md] [--html 报告.html] [--fail-on-change]

  -o               同时写出 Markdown 报告
  --html           同时写出 HTML 可视化报告
  --fail-on-change 存在变更时返回退出码 4（供 CI 判定）
  退出码：0 正常　2 参数或路径错误　3 目录内无工程源文件　4 有变更（仅 --fail-on-change）"""


def _take_opt(argv: list[str], flag: str) -> tuple[str | None, bool]:
    """取选项值。返回 (值, 是否缺值)，缺值不该抛 IndexError 给用户看。"""
    if flag not in argv:
        return None, False
    i = argv.index(flag)
    if i + 1 >= len(argv):
        return None, True
    return argv[i + 1], False


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(_USAGE)
        return 2

    cmd = argv[1]
    if cmd == "analyze" and len(argv) == 3:
        return cmd_analyze(argv[2])
    if cmd == "diff" and len(argv) >= 4:
        out, miss_o = _take_opt(argv, "-o")
        html_out, miss_h = _take_opt(argv, "--html")
        if miss_o:
            print("错误：-o 后面缺少输出文件路径。", file=sys.stderr)
            print(_USAGE, file=sys.stderr)
            return 2
        if miss_h:
            print("错误：--html 后面缺少输出文件路径。", file=sys.stderr)
            print(_USAGE, file=sys.stderr)
            return 2
        return cmd_diff(argv[2], argv[3], out, html_out,
                        fail_on_change="--fail-on-change" in argv)

    print("参数不正确。", file=sys.stderr)
    print(_USAGE, file=sys.stderr)
    return 2


def cli() -> None:
    """控制台入口（供 pyproject 的 console_scripts 调用）。"""
    sys.exit(main(sys.argv))


if __name__ == "__main__":
    cli()
