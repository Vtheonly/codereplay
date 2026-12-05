from __future__ import annotations

import difflib
import json
from pathlib import Path

from .files import Store, atomic_write
from .history import validate_plan
from .models import Plan, ReplayError
from .operations import apply_operations


def export_playback(plan: Plan, store: Store, destination: Path) -> dict:
    """Export a local, self-contained review of the canonical plan and its diffs."""
    validate_plan(plan, store)
    if destination.exists() or destination.is_symlink():
        raise ReplayError("Playback destination must not exist")
    state, steps = {}, []

    def text(blob):
        if not blob:
            return ""
        data = store.get(blob)
        if b"\0" in data or len(data) > 200_000:
            return None
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return None

    for commit in plan.commits:
        before = state
        state = apply_operations(state, commit.operations, store)
        files = []
        for op in commit.operations:
            old_path = op.old_path or op.path
            old = before.get(old_path)
            new = state.get(op.path) if op.action != "delete" else None
            left, right = text(old.blob if old else None), text(new.blob if new else None)
            diff = ("Binary or large resource; content is preserved by hash."
                    if left is None or right is None else "".join(difflib.unified_diff(
                        left.splitlines(keepends=True), right.splitlines(keepends=True),
                        fromfile=old_path if old else "/dev/null", tofile=op.path if new else "/dev/null")))
            files.append({"path": op.path, "old_path": old_path, "action": op.action,
                          "before": left, "after": right, "diff": diff,
                          "old_blob": old.blob if old else None, "new_blob": new.blob if new else None,
                          "old_mode": old.mode if old else None, "new_mode": new.mode if new else None})
        steps.append({"id": commit.id, "message": commit.message, "summary": commit.summary,
                      "timestamp": commit.timestamp, "dependencies": commit.dependencies,
                      "explanation": plan.provenance.get("explanations", {}).get(commit.id), "files": files})
    payload = json.dumps({"source": plan.source, "target": plan.target, "steps": steps}, ensure_ascii=True)
    # Embedded data cannot terminate the JSON script element or inject markup.
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    atomic_write(destination, (HTML.replace("__PAYLOAD__", payload)).encode())
    return {"out": str(destination), "commits": len(steps), "target": plan.target}


HTML = r'''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>CodeReplay · history review</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#0d1420;color:#dce4ef;font:15px system-ui}header{padding:20px 24px;border-bottom:1px solid #29374c}h1{margin:0;font-size:22px}p{line-height:1.5}.muted{color:#a3b3c7}nav{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:15px}button,select,input{background:#17263a;color:inherit;border:1px solid #3c5270;border-radius:6px;padding:9px}button{cursor:pointer}button:disabled{opacity:.4}input{flex:1;min-width:180px}main{display:grid;grid-template-columns:280px minmax(0,1fr);min-height:70vh}aside{padding:16px;border-right:1px solid #29374c}aside button{display:block;text-align:left;width:100%;margin-bottom:7px;overflow-wrap:anywhere}aside button[aria-pressed=true]{border-color:#6fe0c3;background:#203d44}article{padding:24px;min-width:0}h2{margin-top:0;font-size:22px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#111e30;padding:18px;border:1px solid #29374c;border-radius:8px;font:13px/1.6 monospace}.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.badge{background:#234b43;color:#a1f1d7;border-radius:20px;padding:4px 10px;font-size:12px}details{margin-top:20px}.empty{padding:24px;color:#a3b3c7}@media(max-width:700px){main{grid-template-columns:1fr}aside{max-height:180px;overflow:auto;border-bottom:1px solid #29374c}article{padding:16px}}:focus-visible{outline:3px solid #6fe0c3;outline-offset:2px}
</style>
<header><div class="row"><h1>CodeReplay</h1><span class="badge">Reconstructed history</span></div>
<p class="muted">Review each commit and its actual changes. Dates describe a simulated development sequence.</p>
<nav aria-label="Playback"><button id="prev">← Previous</button><strong id="counter" aria-live="polite"></strong><button id="next">Next →</button><input id="seek" type="range" min="0" value="0" aria-label="Commit"><select id="view" aria-label="Code view"><option value="diff">Diff</option><option value="after">After</option><option value="before">Before</option></select></nav>
</header><main><aside aria-label="Changed files"><input id="filter" aria-label="Filter changed files" placeholder="Filter files…"><div id="files"></div></aside><article><h2 id="subject"></h2><div id="stamp" class="muted"></div><p id="summary"></p><pre id="explanation" hidden></pre><div class="row"><strong id="path"></strong><span id="action" class="badge"></span></div><pre id="code" tabindex="0"></pre><details><summary>Technical details</summary><pre id="details"></pre></details></article></main>
<script id="data" type="application/json">__PAYLOAD__</script>
<script>
const data=JSON.parse(document.getElementById('data').textContent),$=id=>document.getElementById(id);let index=0,selected=0;
$('seek').max=data.steps.length-1;
function render(){const step=data.steps[index];selected=Math.min(selected,step.files.length-1);$('counter').textContent=`${index+1} / ${data.steps.length}`;$('seek').value=index;$('prev').disabled=index===0;$('next').disabled=index===data.steps.length-1;$('subject').textContent=step.message;$('stamp').textContent=step.timestamp;$('summary').textContent=step.summary;
const explanation=step.explanation;$('explanation').hidden=!explanation;$('explanation').textContent=explanation?JSON.stringify(explanation,null,2):'';
$('files').replaceChildren();const filter=$('filter').value.toLowerCase();step.files.forEach((f,i)=>{if(!f.path.toLowerCase().includes(filter))return;const b=document.createElement('button');b.textContent=f.path;b.setAttribute('aria-pressed',String(i===selected));b.onclick=()=>{selected=i;render()};$('files').append(b)});
const file=step.files[selected];$('path').textContent=file.path;$('action').textContent=file.action;$('code').textContent=file[$('view').value]??'Binary or large resource; see hashes in technical details.';$('details').textContent=JSON.stringify({step:step.id,dependencies:step.dependencies,source:data.source,target:data.target,old_blob:file.old_blob,new_blob:file.new_blob,old_mode:file.old_mode,new_mode:file.new_mode},null,2);location.hash=String(index+1)}
function move(to){index=Math.max(0,Math.min(data.steps.length-1,to));selected=0;render()}
$('prev').onclick=()=>move(index-1);$('next').onclick=()=>move(index+1);$('seek').oninput=()=>move(Number($('seek').value));$('view').onchange=render;$('filter').oninput=render;
document.addEventListener('keydown',e=>{if(['INPUT','SELECT','TEXTAREA'].includes(e.target.tagName))return;if(e.key==='ArrowRight'){e.preventDefault();move(index+1)}if(e.key==='ArrowLeft'){e.preventDefault();move(index-1)}});
move((Number(location.hash.slice(1))||1)-1);
</script></html>'''
