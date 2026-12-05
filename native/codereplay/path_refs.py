from __future__ import annotations

import ast
import posixpath
import re
from pathlib import PurePosixPath


def _char_span(node, text):
    lines = text.splitlines(keepends=True)
    start = sum(map(len,lines[:node.lineno-1])) + len(lines[node.lineno-1].encode()[:node.col_offset].decode())
    end = sum(map(len,lines[:node.end_lineno-1])) + len(lines[node.end_lineno-1].encode()[:node.end_col_offset].decode())
    return start,end



def python_path_references(owner: str, text: str):
    """Resolve __file__/HERE/ROOT Path expressions and their literal components."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    env = {"__file__": PurePosixPath(owner)}
    references = {}

    def literal(node, original_base, result):
        if not isinstance(node,ast.Constant) or not isinstance(node.value,str):
            return
        start,end = _char_span(node,text)
        raw=text[start:end]
        match=re.fullmatch(r"(?:[ruRU])?(['\"])(.*)\1",raw,re.S)
        if match and match.group(2) == node.value:
            first = start + raw.index(match.group(1)) + 1
            references[(first,end-1)] = {"source":owner,"target":str(result),"base":str(original_base),
                                          "start":first,"end":end-1,"value":node.value,
                                          "kind":"python_path","resolved":True}

    def evaluate(node):
        if isinstance(node,ast.Name): return env.get(node.id)
        if isinstance(node,ast.Constant) and isinstance(node.value,str): return node.value
        if isinstance(node,ast.Attribute) and node.attr == "parent":
            value=evaluate(node.value)
            return value.parent if isinstance(value,PurePosixPath) else None
        if isinstance(node,ast.Subscript) and isinstance(node.value,ast.Attribute) and node.value.attr == "parents":
            base=evaluate(node.value.value)
            if isinstance(base,PurePosixPath) and isinstance(node.slice,ast.Constant) and isinstance(node.slice.value,int):
                try: return base.parents[node.slice.value]
                except IndexError: return None
        if isinstance(node,ast.Call):
            if isinstance(node.func,ast.Name) and node.func.id == "Path" and len(node.args)==1:
                value=evaluate(node.args[0])
                return value if isinstance(value,PurePosixPath) else None
            if isinstance(node.func,ast.Attribute) and node.func.attr in {"resolve","absolute"} and not node.args:
                return evaluate(node.func.value)
        if isinstance(node,ast.BinOp) and isinstance(node.op,ast.Div):
            base, value=evaluate(node.left),evaluate(node.right)
            if isinstance(base,PurePosixPath) and isinstance(value,str) and not value.startswith("/"):
                result=PurePosixPath(posixpath.normpath(str(base/value)))
                literal(node.right,base,result)
                return result
        return None

    for node in tree.body:
        if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name):
            value=evaluate(node.value)
            if value is not None: env[node.targets[0].id]=value
    # Refuse global-name assumptions when functions can rebind the path constants.
    for node in ast.walk(tree):
        if isinstance(node,ast.Global):
            for name in node.names: env.pop(name,None)
    for node in ast.walk(tree):
        if isinstance(node,ast.BinOp): evaluate(node)
    return list(references.values())
