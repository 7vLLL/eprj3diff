#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""eprj3diff 单元测试：全部为确定性纯函数断言，不依赖编辑器与网络。"""

import sys
import os
import shutil
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from eprj3diff.eprj3diff import (  # noqa: E402
    parse_line,
    split_documents,
    Component,
    diff_components,
)


class TestRecordParsing(unittest.TestCase):
    def test_normal_record(self):
        line = '{"type":"COMPONENT","ticket":61,"id":"e1"}||{"x":1,"y":2}|'
        r = parse_line(line)
        self.assertIsNotNone(r)
        self.assertEqual(r.rtype, "COMPONENT")
        self.assertEqual(r.ticket, 61)
        self.assertEqual(r.rid, "e1")
        self.assertEqual(r.payload, {"x": 1, "y": 2})

    def test_empty_payload_is_legal(self):
        # 真实工程里存在 `{"type":"ATTR",...}|||` 这种空载荷形态
        r = parse_line('{"type":"ATTR","ticket":34,"id":"e536"}|||')
        self.assertIsNotNone(r)
        self.assertEqual(r.payload, {})

    def test_missing_separator_returns_none(self):
        self.assertIsNone(parse_line('{"type":"ATTR"}'))

    def test_blank_line_returns_none(self):
        self.assertIsNone(parse_line("   \n"))

    def test_broken_json_shell_returns_none(self):
        self.assertIsNone(parse_line('{"type":||{}|'))


class TestDocumentSplit(unittest.TestCase):
    def test_split_by_dochead(self):
        lines = [
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"a"}|',
            '{"type":"META","ticket":2,"id":"META"}||{"title":"t"}|',
            '{"type":"DOCHEAD","ticket":3}||{"docType":"SCH_PAGE","uuid":"b"}|',
            '{"type":"COMPONENT","ticket":4,"id":"e1"}||{"x":0,"y":0}|',
        ]
        recs = [parse_line(x) for x in lines]
        docs = split_documents([r for r in recs if r])
        self.assertEqual(len(docs), 2)
        self.assertEqual(docs[0].doc_type, "SYMBOL")
        self.assertEqual(docs[1].doc_type, "SCH_PAGE")
        self.assertEqual(len(docs[1].records), 1)


def comp(cid, desig="", x=0.0, y=0.0, rot=0.0, dev="", duid="", attrs=None):
    return Component(cid=cid, document_uuid="d", device_name=dev, device_uuid=duid,
                     x=x, y=y, rotation=rot, designator=desig, attrs=attrs or {})


class TestDiff(unittest.TestCase):
    def test_moved_component_is_not_add_remove(self):
        """回归测试：位置不能进对齐键，否则移动会被误报为删除+新增。"""
        a = [comp("e1", x=0, y=0, dev="R0603")]
        b = [comp("e1", x=100, y=0, dev="R0603")]
        kinds = sorted(c.kind for c in diff_components(a, b))
        self.assertEqual(kinds, ["moved"])

    def test_added_component(self):
        a = []
        b = [comp("e2", dev="C0402")]
        ch = diff_components(a, b)
        self.assertEqual([c.kind for c in ch], ["added"])

    def test_removed_component(self):
        a = [comp("e2", dev="C0402")]
        b = []
        ch = diff_components(a, b)
        self.assertEqual([c.kind for c in ch], ["removed"])

    def test_attribute_change(self):
        a = [comp("e1", desig="R1", attrs={"Value": "10k"})]
        b = [comp("e1", desig="R1", attrs={"Value": "22k"})]
        ch = diff_components(a, b)
        self.assertEqual(len(ch), 1)
        self.assertEqual(ch[0].entity, "属性")
        self.assertIn("10k", ch[0].detail)
        self.assertIn("22k", ch[0].detail)

    def test_designator_fallback_when_id_differs(self):
        """跨工程导出时 id 不通用，应退化为位号对齐，不能报成一删一增。"""
        a = [comp("aaa", desig="R1", x=0, y=0, dev="R0603")]
        b = [comp("bbb", desig="R1", x=50, y=0, dev="R0603")]
        ch = diff_components(a, b)
        self.assertEqual([c.kind for c in ch], ["moved"])

    def test_identical_versions_produce_no_change(self):
        a = [comp("e1", desig="R1", x=1, y=2, attrs={"Value": "1k"})]
        b = [comp("e1", desig="R1", x=1, y=2, attrs={"Value": "1k"})]
        self.assertEqual(diff_components(a, b), [])


class TestNetLabelLayer(unittest.TestCase):
    """网络层：网络名只在标签图元上，WIRE 不携带网络名（真机实测结论）。"""

    def _write(self, lines):
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".esch2")
        os.close(fd)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("".join(x if x.endswith("\n") else x + "\n" for x in lines))
        self.addCleanup(os.remove, path)
        return path

    def test_wire_net_is_ignored(self):
        """回归测试：WIRE 载荷实测只有 zIndex，不能凭 payload.net 统计网络。"""
        from eprj3diff.eprj3diff import extract_nets
        path = self._write([
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"a"}|',
            '{"type":"WIRE","ticket":2,"id":"w1"}||{"net":"VCC"}|',
            '{"type":"NETLABEL","ticket":3,"id":"l1"}||{"net":"GND"}|',
        ])
        nets = extract_nets(path)
        self.assertNotIn("VCC", nets)
        self.assertEqual(nets["GND"]["标签数"], 1)

    def test_library_document_nets_ignored(self):
        from eprj3diff.eprj3diff import extract_nets
        path = self._write([
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"s"}|',
            '{"type":"NETLABEL","ticket":2,"id":"l1"}||{"net":"VCC"}|',
            '{"type":"DOCHEAD","ticket":3}||{"docType":"SCH_PAGE","uuid":"a"}|',
            '{"type":"NETLABEL","ticket":4,"id":"l2"}||{"net":"GND"}|',
        ])
        nets = extract_nets(path)
        self.assertNotIn("VCC", nets)
        self.assertIn("GND", nets)

    def test_net_added_and_removed(self):
        from eprj3diff.eprj3diff import diff_nets
        a = {"VCC": {"标签数": 1}}
        b = {"GND": {"标签数": 2}}
        kinds = sorted(c.kind for c in diff_nets(a, b))
        self.assertEqual(kinds, ["added", "removed"])

    def test_net_label_count_change(self):
        from eprj3diff.eprj3diff import diff_nets
        ch = diff_nets({"VCC": {"标签数": 2}}, {"VCC": {"标签数": 5}})
        self.assertEqual(len(ch), 1)
        self.assertIn("2 → 5", ch[0].detail)


    def test_net_name_from_attr_on_wire(self):
        """真机形态：网络名是挂在导线上的 ATTR(key="NET")，不是 NETLABEL。

        这一条来自 JLCEDA Pro 4.1.78 实测，修的是「真实工程上网络层恒为 0」的漏报。
        """
        from eprj3diff.eprj3diff import extract_nets
        path = self._write([
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"a"}|',
            '{"type":"WIRE","ticket":2,"id":"w1"}||{"zIndex":1}|',
            '{"type":"ATTR","ticket":3,"id":"a1"}||{"key":"NET","value":"VCC","parentId":"w1"}|',
        ])
        nets = extract_nets(path)
        self.assertEqual(nets["VCC"], {"标签数": 1})

    def test_net_attr_not_on_wire_is_ignored(self):
        """parentId 不指向导线的 NET 属性不能算网络，避免把器件属性算进来。"""
        from eprj3diff.eprj3diff import extract_nets
        path = self._write([
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"a"}|',
            '{"type":"WIRE","ticket":2,"id":"w1"}||{"zIndex":1}|',
            '{"type":"ATTR","ticket":3,"id":"a1"}||{"key":"NET","value":"VCC","parentId":"not-a-wire"}|',
        ])
        self.assertEqual(extract_nets(path), {})

    def test_other_attr_key_is_not_net(self):
        from eprj3diff.eprj3diff import extract_nets
        path = self._write([
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"a"}|',
            '{"type":"WIRE","ticket":2,"id":"w1"}||{"zIndex":1}|',
            '{"type":"ATTR","ticket":3,"id":"a1"}||{"key":"Designator","value":"R1","parentId":"w1"}|',
        ])
        self.assertEqual(extract_nets(path), {})


class TestWireLayer(unittest.TestCase):
    """导线层：几何在 LINE 记录上，lineGroup 指向 WIRE。"""

    def _write(self, lines):
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".esch2")
        os.close(fd)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("".join(x if x.endswith("\n") else x + "\n" for x in lines))
        self.addCleanup(os.remove, path)
        return path

    def test_extract_line_geometry(self):
        from eprj3diff.eprj3diff import extract_wires
        path = self._write([
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"a"}|',
            '{"type":"LINE","ticket":2,"id":"e1"}||{"startX":0,"startY":0,"endX":30,"endY":40,"lineGroup":"w1"}|',
        ])
        segs = extract_wires(path)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0][:4], (0.0, 0.0, 30.0, 40.0))
        self.assertEqual(segs[0][4], "w1")

    def test_symbol_document_lines_excluded(self):
        from eprj3diff.eprj3diff import extract_wires
        path = self._write([
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"s"}|',
            '{"type":"LINE","ticket":2,"id":"e1"}||{"startX":0,"startY":0,"endX":1,"endY":1}|',
        ])
        self.assertEqual(extract_wires(path), [])

    def test_wire_length(self):
        from eprj3diff.eprj3diff import wire_length
        self.assertEqual(wire_length([(0, 0, 30, 40, "w")]), 50.0)

    def test_diff_wires_added_removed(self):
        from eprj3diff.eprj3diff import diff_wires
        a = [(0.0, 0.0, 10.0, 0.0, "w1")]
        b = [(0.0, 0.0, 10.0, 0.0, "w1"), (10.0, 0.0, 20.0, 0.0, "w1")]
        summary, changes = diff_wires(a, b)
        self.assertEqual(summary["新增段"], 1)
        self.assertEqual(summary["删除段"], 0)
        self.assertEqual(summary["总长"], (10.0, 20.0))
        self.assertTrue(changes)


class TestRobustness(unittest.TestCase):
    """入参错误与脏数据：不能崩栈，也不能静默放过。"""

    def test_missing_path_returns_2(self):
        from eprj3diff.eprj3diff import main
        with open(os.devnull, "w") as null:
            old = sys.stderr
            sys.stderr = null
            try:
                rc = main(["eprj3diff", "analyze", "D:/definitely/not/here"])
            finally:
                sys.stderr = old
        self.assertEqual(rc, 2)

    def test_empty_dir_returns_3(self):
        """空目录若返回 0，用户会以为工程里真的没有器件。"""
        import tempfile
        from eprj3diff.eprj3diff import main
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.devnull, "w") as null:
            old = sys.stderr
            sys.stderr = null
            try:
                rc = main(["eprj3diff", "analyze", d])
            finally:
                sys.stderr = old
        self.assertEqual(rc, 3)

    def test_bad_lines_are_counted(self):
        """无法解析的行必须计入 issues，而不是静默丢弃。"""
        from eprj3diff.eprj3diff import load_project
        d = os.path.join(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "sch", "X"))
        with open(os.path.join(d, "sch", "X", "P1.esch2"), "w", encoding="utf-8") as fh:
            fh.write('{"type":"DOCHEAD"}||{"docType":"SCH_PAGE"}\n')
            fh.write("这不是 JSON 的一行乱码\n")
            fh.write('{"type":"COMPONENT","id":"c1"}||{"x":1}\n')
        proj = load_project(d)
        self.assertEqual(proj["issues"]["bad_lines"], 1)
        self.assertEqual(len(proj["sources"]), 1)

    def test_option_without_value_returns_2(self):
        from eprj3diff.eprj3diff import main
        with open(os.devnull, "w") as null:
            old = sys.stderr
            sys.stderr = null
            try:
                rc = main(["eprj3diff", "diff", "a", "b", "-o"])
            finally:
                sys.stderr = old
        self.assertEqual(rc, 2)

    def test_fail_on_change_exit_code(self):
        """CI 用法：有变更返回 4，无变更返回 0。"""
        from eprj3diff.eprj3diff import cmd_diff
        here = os.path.dirname(os.path.abspath(__file__))
        v1 = os.path.join(here, "..", "..", "examples", "real-case", "v1")
        v2 = os.path.join(here, "..", "..", "examples", "real-case", "v2")
        with open(os.devnull, "w") as null:
            old_out, old_err = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = null, null
            try:
                rc_changed = cmd_diff(v1, v2, None, None, fail_on_change=True)
                rc_same = cmd_diff(v1, v1, None, None, fail_on_change=True)
            finally:
                sys.stdout, sys.stderr = old_out, old_err
        self.assertEqual(rc_changed, 4)
        self.assertEqual(rc_same, 0)


    def test_wire_merge_hint_when_length_unchanged(self):
        """段数变而总长不变：应给出「导线被合并」的拓扑提示，而非只报增删。"""
        from eprj3diff.eprj3diff import diff_wires
        a = [(100.0, 300.0, 150.0, 300.0, "g1"), (150.0, 300.0, 200.0, 300.0, "g1")]
        b = [(100.0, 300.0, 200.0, 300.0, "g1")]
        ws, changes = diff_wires(a, b)
        self.assertEqual(ws["总长"], (100.0, 100.0))
        hints = [c for c in changes if c.key == "拓扑提示"]
        self.assertEqual(len(hints), 1)
        self.assertIn("合并", hints[0].detail)

    def test_no_wire_hint_when_length_changes(self):
        from eprj3diff.eprj3diff import diff_wires
        a = [(0.0, 0.0, 100.0, 0.0, "g1")]
        b = [(0.0, 0.0, 50.0, 0.0, "g1")]
        _, changes = diff_wires(a, b)
        self.assertEqual([c for c in changes if c.key == "拓扑提示"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
