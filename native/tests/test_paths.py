import subprocess
import sys
import os
import pytest

from codereplay.analysis import build_graph
from codereplay.files import Store
from codereplay.transforms import transform
from codereplay.models import ReplayError


def test_python_module_move_updates_imports_cli_paths_and_docker(tmp_path):
    source=tmp_path/'source';source.mkdir()
    (source/'cloud').mkdir();(source/'cloud/__init__.py').write_text('')
    (source/'cloud/cloud_api.py').write_text('def answer():\n    return 42\n')
    (source/'main.py').write_text('from cloud.cloud_api import answer\nprint(answer())\n')
    (source/'launch.py').write_text('from pathlib import Path\nROOT=Path(__file__).resolve().parent\nAPI=ROOT / "cloud" / "cloud_api.py"\nprint(API.name)\n')
    (source/'Dockerfile').write_text('FROM python:3.12\nCOPY cloud /app/cloud\nCMD ["python", "cloud/cloud_api.py"]\n')
    (source/'run.sh').write_text('python3 cloud/cloud_api.py\n')
    store=Store(tmp_path/'store');original=store.scan(source)
    graph=build_graph(original,store)
    assert any(r.get('kind')=='python_path' and r['target']=='cloud/cloud_api.py' for r in graph.references)
    target,report=transform(original,store,tmp_path/'target',{'source':original.tree_hash,
        'paths':[{'old':'cloud/cloud_api.py','new':'cloud/api.py'}]})
    root=tmp_path/'target'
    assert not (root/'cloud/cloud_api.py').exists()
    assert 'from cloud.api import answer' in (root/'main.py').read_text()
    assert '"api.py"' in (root/'launch.py').read_text()
    assert 'cloud/api.py' in (root/'Dockerfile').read_text()
    assert 'cloud/api.py' in (root/'run.sh').read_text()
    assert subprocess.check_output([sys.executable,'-B','main.py'],cwd=root)==b'42\n'
    assert subprocess.check_output([sys.executable,'-B','launch.py'],cwd=root)==b'api.py\n'
    assert report['stages'][0]['operations']


def test_python_package_directory_move_propagates_imports_and_resource_paths(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'oldpkg').mkdir()
    (source/'oldpkg/__init__.py').write_text('')
    (source/'oldpkg/calc.py').write_text('value=42\n')
    (source/'main.py').write_text('from oldpkg.calc import value\nprint(value)\n')
    (source/'config.json').write_text('{"path":"oldpkg/calc.py", "name":"oldpkg"}')
    (source/'Dockerfile').write_text('FROM python:3.12\nWORKDIR /app\nCOPY oldpkg /app/oldpkg\n')
    store=Store(tmp_path/'store');original=store.scan(source)
    target,report=transform(original,store,tmp_path/'target',{'source':original.tree_hash,
        'paths':[{'old':'oldpkg','new':'core'}]})
    root=tmp_path/'target'
    assert (root/'core/calc.py').is_file()
    assert '"path":"core/calc.py"' in (root/'config.json').read_text()
    assert '"name":"oldpkg"' in (root/'config.json').read_text()
    assert 'COPY core /app/core' in (root/'Dockerfile').read_text()
    assert subprocess.check_output([sys.executable,'-B','main.py'],cwd=root)==b'42\n'
    assert len(report['paths'][0]['files'])==2


def test_document_move_rewrites_outgoing_relative_asset_links(tmp_path):
    source=tmp_path/'source';source.mkdir()
    (source/'guide.html').write_text('<img src="picture.png">')
    (source/'picture.png').write_bytes(b'\x89PNG\0')
    store=Store(tmp_path/'store');before=store.scan(source)
    transform(before,store,tmp_path/'target',{'source':before.tree_hash,
        'paths':[{'old':'guide.html','new':'docs/guide.html'}]})
    assert (tmp_path/'target/docs/guide.html').read_text()=='<img src="../picture.png">'


def test_directory_move_preserves_links_to_and_from_moved_files(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'assets').mkdir()
    (source/'outside.txt').write_text('outside')
    (source/'assets/data.txt').write_text('payload')
    (source/'current').symlink_to('assets/data.txt')
    (source/'assets/outside').symlink_to('../outside.txt')
    store=Store(tmp_path/'store');before=store.scan(source)
    transform(before,store,tmp_path/'target',{'source':before.tree_hash,
        'paths':[{'old':'assets','new':'static/assets'}]})
    root=tmp_path/'target'
    assert os.readlink(root/'current')=='static/assets/data.txt'
    assert os.readlink(root/'static/assets/outside')=='../../outside.txt'
    assert (root/'current').read_text()=='payload'
    assert (root/'static/assets/outside').read_text()=='outside'


def test_reviewed_reference_rejects_unknown_owner_without_publishing(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'guide.html').write_text('hello')
    store=Store(tmp_path/'store');before=store.scan(source)
    with pytest.raises(ReplayError,match='existing text file'):
        transform(before,store,tmp_path/'target',{'source':before.tree_hash,'paths':[
            {'old':'guide.html','new':'docs/guide.html',
             'reviewed_references':[{'path':'missing.md','line':1,'column':0}]}]})
    assert not (tmp_path/'target').exists()


def test_javascript_file_move_uses_compiler_to_update_extensionless_imports(tmp_path):
    source=tmp_path/'source';source.mkdir()
    (source/'package.json').write_text('{"type":"module"}')
    (source/'values.js').write_text('export const value=42;\n')
    (source/'main.js').write_text('import {value} from "./values.js";\nconsole.log(value);\n')
    store=Store(tmp_path/'store');before=store.scan(source)
    transform(before,store,tmp_path/'target',{'source':before.tree_hash,
        'paths':[{'old':'values.js','new':'lib/amounts.js'}]})
    assert './lib/amounts.js' in (tmp_path/'target/main.js').read_text()
    assert subprocess.check_output(['node','main.js'],cwd=tmp_path/'target')==b'42\n'
