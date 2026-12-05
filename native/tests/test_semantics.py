import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from codereplay.files import Store
from codereplay.models import ReplayError
from codereplay.transforms import transform


def position(text, name):
    for line, value in enumerate(text.splitlines(), 1):
        if name in value:
            return line, value.index(name)
    raise AssertionError(name)


def refactor(tmp_path, files, target, old, new, **options):
    root = tmp_path / "source"
    root.mkdir()
    for path, text in files.items():
        file = root / path
        file.parent.mkdir(parents=True,exist_ok=True)
        file.write_bytes(text.encode())
    store = Store(tmp_path / "store")
    source = store.scan(root)
    line, column = position(files[target], old)
    snap, report = transform(source,store,tmp_path / "target", {"source":source.tree_hash,
        "renames":[{"path":target,"line":line,"column":column,"new_name":new,**options}]})
    return tmp_path / "target", report


def test_python_function_cross_file_alias_and_keyword_references(tmp_path):
    root, report = refactor(tmp_path, {
        "helpers.py": "def calculate(amount):\n    return amount * 2\n",
        "main.py": "from helpers import calculate as run\nprint(run(amount=4))\n",
    }, "helpers.py", "calculate", "double_value", review_public=True)
    assert "from helpers import double_value as run" in (root / "main.py").read_text()
    assert subprocess.check_output([sys.executable,"-B","main.py"],cwd=root) == b"8\n"
    assert len(report["symbols"]) == 2


def test_python_parameter_and_nested_reference(tmp_path):
    root, report = refactor(tmp_path, {
        "main.py":"def calculate(long_parameter):\n    def inner():\n        return long_parameter\n    return inner()\nprint(calculate(long_parameter=4))\n"
    }, "main.py","long_parameter","amount",review_public=True)
    assert "calculate(amount=4)" in (root / "main.py").read_text()
    assert subprocess.check_output([sys.executable,"-B","main.py"],cwd=root) == b"4\n"


@pytest.mark.skipif(not shutil.which("node"),reason="Node.js unavailable")
@pytest.mark.parametrize("suffix", ["ts","js"])
def test_compiler_service_updates_cross_file_imports_without_strings(tmp_path,suffix):
    annotation = ": number" if suffix == "ts" else ""
    extension = "./math.js" if suffix == "ts" else "./math.js"
    root, report = refactor(tmp_path, {
        f"math.{suffix}":f"export function calculate(value{annotation}) {{ return value * 2; }}\n",
        f"main.{suffix}":f"import {{ calculate }} from '{extension}';\nconsole.log(calculate(4));\nconst message = 'calculate';\n",
        "package.json":'{"type":"module"}',
    },f"math.{suffix}","calculate","doubleValue",review_public=True)
    assert "doubleValue" in (root / f"main.{suffix}").read_text()
    assert "'calculate'" in (root / f"main.{suffix}").read_text()
    assert len(report["symbols"]) == 2
    if suffix == "js":
        assert subprocess.check_output(["node","main.js"],cwd=root) == b"8\n"
    else:
        tsc=subprocess.check_output(["node","-p","require.resolve('typescript/bin/tsc')"],
                                    cwd=Path(__file__).parents[2],text=True).strip()
        subprocess.run(["node",str(tsc),"--noEmit","--target","ES2022","--module","NodeNext","--moduleResolution","NodeNext","math.ts","main.ts"],cwd=root,check=True,capture_output=True)


@pytest.mark.skipif(not shutil.which("clangd"),reason="clangd unavailable")
@pytest.mark.parametrize("suffix", ["cpp","c"])
def test_clangd_updates_header_and_calls_then_compiles(tmp_path,suffix):
    root, report = refactor(tmp_path, {
        "math.h":"int calculate(int value);\n",
        f"math.{suffix}":'#include "math.h"\nint calculate(int value) { return value * 2; }\n',
        f"main.{suffix}":'#include "math.h"\nint main() { return calculate(4) == 8 ? 0 : 1; }\n',
    },f"math.{suffix}","calculate","double_value",review_public=True)
    assert "double_value" in (root / "math.h").read_text()
    assert "double_value" in (root / f"main.{suffix}").read_text()
    compiler="gcc" if suffix=="c" else "g++"
    subprocess.run([compiler,f"math.{suffix}",f"main.{suffix}","-o","app"],cwd=root,check=True,capture_output=True)
    subprocess.run([str(root / "app")],check=True)


@pytest.mark.skipif(not shutil.which("java"),reason="JDK unavailable")
def test_javac_elements_update_cross_file_calls_and_shadowing(tmp_path):
    root, report = refactor(tmp_path, {
        "MathUtil.java":"class MathUtil { static int calculate(int value) { return value * 2; } }\n",
        "App.java":"class App { public static void main(String[] args) { System.out.println(MathUtil.calculate(4)); } }\n",
    },"MathUtil.java","calculate","doubleValue")
    assert "MathUtil.doubleValue(4)" in (root / "App.java").read_text()
    helper=tmp_path / "CompileFixture.java"
    helper.write_text('class CompileFixture { public static void main(String[] args) { System.exit(javax.tools.ToolProvider.getSystemJavaCompiler().run(null,null,null,args)); } }')
    subprocess.run(["java",str(helper),"-d",str(tmp_path / "classes"),str(root / "MathUtil.java"),str(root / "App.java")],check=True,capture_output=True)
    assert subprocess.check_output(["java","-cp",str(tmp_path / "classes"),"App"]) == b"8\n"
    assert len(report["symbols"]) == 2


def test_bash_scoped_local_variable_keeps_quoted_text_and_behaviour(tmp_path):
    root, report = refactor(tmp_path, {
        "run.sh":'#!/bin/bash\nwork() { local temporary=4; printf "%s\\n" "$temporary"; }\nwork\n'
    },"run.sh","temporary","amount")
    assert 'local amount=4' in (root / "run.sh").read_text()
    assert subprocess.check_output(["bash","run.sh"],cwd=root) == b"4\n"
    assert report["symbols"][0]["engine"] == "bash-local-scope"


def test_bash_dynamic_scope_is_rejected(tmp_path):
    with pytest.raises(ReplayError,match="dynamically"):
        refactor(tmp_path,{"run.sh":'work() { local temporary=4; other; }\nother() { printf "%s" "$temporary"; }\n'},
                 "run.sh","temporary","amount")
