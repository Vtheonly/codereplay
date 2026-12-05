import subprocess
from pathlib import Path

import pytest

from codereplay.analysis import build_graph, parse
from codereplay.files import Store
from codereplay.history import make_plan, progressive_states, reconstruct


def test_python_declares_interfaces_then_implements_bodies_with_exact_final_bytes(tmp_path):
    import ast
    root = tmp_path / 'source';root.mkdir()
    code = ('class Counter:\r\n'
            '    def __init__(self, value):\r\n        self.value = value\r\n'
            '    def total(self):\r\n        return self.value * 2\r\n'
            'def answer():\r\n    label = "résultat"\r\n    return Counter(21).total()\r\n'
            'print(answer())\r\n').encode()
    (root/'app.py').write_bytes(code)
    store=Store(tmp_path/'store');snap=store.scan(root)
    stages=progressive_states(snap.entries[0],store)
    assert stages[-1] == code and len(stages) == 4
    initial=ast.parse(stages[0].decode())
    functions=[n for n in ast.walk(initial) if isinstance(n,ast.FunctionDef)]
    assert {n.name for n in functions} == {'__init__','total','answer'}
    assert all(len(n.body)==1 and isinstance(n.body[0],ast.Pass) for n in functions)
    for stage in stages:compile(stage.decode(),'app.py','exec')
    assert subprocess.check_output(['python3',str(root/'app.py')]) == b'42\n'


@pytest.mark.parametrize('name,language,code',[
    ('app.c','c','#include <stdio.h>\nstatic const char *message="a complete declaration for the first stage";\nint answer(void) { return 42; }\nint main(void) { printf("%d\\n",answer()); return 0; }\n'),
    ('app.cpp','cpp','#include <iostream>\nstatic const char *message="a complete declaration for the first stage";\nint answer() { return 42; }\nint main() { std::cout << answer() << "\\n"; }\n'),
    ('app.js','javascript','const message="a complete declaration for the first stage of this example project";\nfunction answer() { return 42; }\nconsole.log(answer());\n'),
    ('app.ts','typescript','const message: string="a complete declaration for the first stage of this example project";\nfunction answer(): number { return 42; }\nconsole.log(answer());\n'),
    ('App.java','java','class App {\n static final String message="a complete declaration for the first stage of the project";\n static int answer() { return 42; }\n public static void main(String[] args) { System.out.println(answer()); }\n}\n'),
    ('app.sh','bash','#!/usr/bin/env bash\nanswer() {\n  local message="a complete declaration for the first stage of the example project"\n  echo 42\n}\nanswer\n')])
def test_polyglot_fragments_are_complete_declarations_and_preserve_final_bytes(tmp_path,name,language,code):
    source=tmp_path/'source';source.mkdir();(source/name).write_text(code)
    store=Store(tmp_path/'store');snapshot=store.scan(source)
    states=progressive_states(snapshot.entries[0],store)
    assert len(states)>1
    assert states[-1]==code.encode()
    for data in states:assert not parse(language,data).root_node.has_error
    plan=make_plan(snapshot,snapshot,build_graph(snapshot,store),store,
                   start='2026-11-01T00:00:00Z',end='2026-12-01T00:00:00Z',granularity='fine')
    assert len(plan.commits)==len(states)
    result=reconstruct(plan,store,tmp_path/'reconstructed')
    assert result['verified']
    if language in {'c','cpp'}:
        compiler='gcc' if language=='c' else 'g++'
        for index,data in enumerate(states):
            file=tmp_path/f'phase{index}{Path(name).suffix}';file.write_bytes(data)
            subprocess.run([compiler,'-fsyntax-only',str(file)],check=True,capture_output=True)
        subprocess.run([compiler,str(tmp_path/'reconstructed'/name),'-o',str(tmp_path/'run')],check=True,capture_output=True)
        assert subprocess.check_output([str(tmp_path/'run')])==b'42\n'
    elif language=='javascript':
        assert subprocess.check_output(['node',str(tmp_path/'reconstructed'/name)])==b'42\n'
    elif language=='java':
        assert subprocess.check_output(['java',str(tmp_path/'reconstructed'/name)])==b'42\n'
    elif language=='bash':
        for data in states:subprocess.run(['bash','-n'],input=data,check=True)
        assert subprocess.check_output(['bash',str(tmp_path/'reconstructed'/name)])==b'42\n'


def test_atomic_granularity_and_weekday_timeline(tmp_path):
    source=tmp_path/'source';source.mkdir()
    (source/'app.py').write_text('def answer():\n    return "'+('long string '*20)+'"\n\nprint(answer())\n')
    store=Store(tmp_path/'store');snapshot=store.scan(source)
    plan=make_plan(snapshot,snapshot,build_graph(snapshot,store),store,
        start='2026-11-01T00:00:00Z',end='2026-12-01T00:00:00Z',granularity='atomic',skip_weekends=True)
    assert len(plan.commits)==1
    from datetime import datetime
    assert datetime.fromisoformat(plan.commits[0].timestamp).weekday()<5
