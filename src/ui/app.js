/* global marked, mermaid, katex, monaco, require */

import { notebookDiff } from './notebook.js';
import { createRecall } from './recall.js';
import { renderDemo } from './apds-demos.js';
import { renderNotebook, revealNotebookChange } from './notebook-view.js';

const state = {
  notebook: null,
  notebookError: null,
  rawNotebook: false,
  fullNotebook: false,
  pendingReveal: false,
  renderVersion: 0,
  diffSubscription: null,
  request: 0,
  recall: null,
  session: null,
  steps: [],
  currentStep: null,
  currentFileIndex: 0,
  diffEditor: null,
};

marked.setOptions({ gfm: true, breaks: false });
mermaid.initialize({ startOnLoad: false, theme: 'dark', securityLevel: 'loose' });

require.config({
  paths: { vs: 'https://cdn.jsdelivr.net/npm/monaco-editor@0.52.0/min/vs' },
});

async function bootstrap() {
  const session = await fetch('/api/session').then((r) => r.json());
  state.session = session;
  state.steps = session.steps;

  document.getElementById('project-name').textContent = session.project_name;
  document.getElementById('session-meta').innerHTML = `
    <span class="badge ${session.verified ? 'ok' : 'bad'}">
      ${session.verified ? '✓ verified' : '⚠ unverified'}
    </span>
    <span class="badge">${session.scope_type}</span>
    <span class="badge">${session.steps.length} steps</span>
  `;

  renderStepList();
  if(session.project_name==='APDS confirmed homework — Student cohort and Titanic'){
    try {
      const response=await fetch('/apds-recall.json');
      if(!response.ok)throw new Error('Recall data unavailable');
      const cards=await response.json();
      const root=document.getElementById('recall');root.hidden=false;
      state.recall=createRecall(root,cards);
    }catch(e){console.warn('Recall practice unavailable:',e);}
  }

  require(['vs/editor/editor.main'], () => {
    state.diffEditor = monaco.editor.createDiffEditor(document.getElementById('diff'), {
      theme: 'vs-dark',
      fontSize: layout.code,
      mouseWheelZoom: false,
      automaticLayout: true,
      readOnly: true,
      renderSideBySide: true,
      ignoreTrimWhitespace: false,
      renderOverviewRuler: true,
      originalEditable: false,
    });
    applyLayout();
    if (state.steps.length > 0) selectStep(state.steps[0].step_id);
  });
}

function renderStepList() {
  const list = document.getElementById('step-list');
  list.innerHTML = '';
  for (const s of state.steps) {
    const li = document.createElement('li');
    li.textContent = `[${s.step_id}] ${s.title}`;
    li.dataset.stepId = String(s.step_id);
    li.onclick = () => selectStep(s.step_id);
    list.appendChild(li);
  }
}

async function selectStep(id) {
  const request = ++state.request;
  const response = await fetch(`/api/steps/${id}`);
  if (!response.ok) throw new Error(`Could not load step ${id}`);
  const step = await response.json();
  if (request !== state.request) return;
  state.currentStep = step;
  state.currentFileIndex = 0;

  document.querySelectorAll('#step-list li').forEach((li) => {
    li.classList.toggle('active', Number(li.dataset.stepId) === id);
  });
  document.getElementById('step-title').textContent =
    `Step ${state.currentStep.step_id}: ${state.currentStep.title}`;

  renderFileTabs();
  prepareFile();
  renderExplanation();
}

function renderFileTabs() {
  const tabs = document.getElementById('file-tabs');
  tabs.innerHTML = '';
  state.currentStep.files.forEach((f, i) => {
    const t = document.createElement('button');
    let label = f.path;
    if (f.action === 'RENAME') label = `${f.old_path} → ${f.path}`;
    else if (f.action === 'CREATE') label = `＋ ${f.path}`;
    else if (f.action === 'DELETE') label = `－ ${f.path}`;
    t.textContent = label;
    t.className = 'tab' + (i === state.currentFileIndex ? ' active' : '');
    t.onclick = () => {
      state.currentFileIndex = i;
      renderFileTabs();
      prepareFile();
    };
    tabs.appendChild(t);
  });
}

const $ = id => document.getElementById(id);

function prepareFile() {
  const file = state.currentStep?.files[state.currentFileIndex];
  state.notebook = null; state.notebookError = null; state.rawNotebook = false;
  $('all-cells').checked = state.fullNotebook;
  if (file && /\.ipynb$/i.test(file.path)) {
    try { state.notebook = notebookDiff(file.old_content, file.new_content); }
    catch (e) { state.notebookError = e.message; state.rawNotebook = true; }
  }
  $('notebook-toolbar').hidden = !state.notebook && !state.notebookError;
  renderFileDiff();
}
function clearModels(editor){
  const previous=editor.getModel();
  editor.setModel(null);
  previous?.original.dispose();previous?.modified.dispose();
}
function renderFileDiff() {
  if (!state.diffEditor) return;
  const file = state.currentStep?.files[state.currentFileIndex],editor=state.diffEditor;
  const version=++state.renderVersion;
  state.pendingReveal=true;
  state.diffSubscription?.dispose();state.diffSubscription=null;
  const notebookMode=!!state.notebook&&!state.rawNotebook;
  $('notebook-view').hidden=!notebookMode;
  $('diff').hidden=notebookMode;
  $('diff-layout').hidden=notebookMode;
  $('center').classList.toggle('notebook-mode',notebookMode);
  clearModels(editor);
  if (state.notebook || state.notebookError) {
    const raw=state.rawNotebook;
    $('raw-notebook').setAttribute('aria-pressed',String(raw));
    $('raw-notebook').textContent=raw?'Notebook view':'Raw JSON';
    $('raw-notebook').disabled=!!state.notebookError;
    $('all-cells').disabled=raw;
    const count=state.notebook?.cells.filter(c=>c.status!=='unchanged').length??0;
    $('cell-summary').textContent=state.notebookError?'Cannot parse notebook: '+state.notebookError:
      raw?'Raw notebook file':count+' changed '+(count===1?'cell':'cells')+' · '+(state.notebook?.cells.length??0)+' total';
  }
  if(notebookMode){
    renderNotebook($('notebook-view'),state.notebook,$('all-cells').checked);
    requestAnimationFrame(()=>{if(version===state.renderVersion)revealPendingChange();});
    return;
  }
  $('notebook-view').replaceChildren();
  const language=state.rawNotebook?'json':file?.language||'plaintext';
  editor.setModel({original:monaco.editor.createModel(file?.old_content??'',language),
    modified:monaco.editor.createModel(file?.new_content??'',language)});
  state.diffSubscription=editor.onDidUpdateDiff(()=>{if(version===state.renderVersion)revealPendingChange();});
  requestAnimationFrame(()=>{if(version===state.renderVersion){editor.layout();revealPendingChange();}});
}
function revealPendingChange(){
  if(!state.pendingReveal||$('center').hidden)return;
  if(!$('notebook-view').hidden){
    const root=$('notebook-view');
    if(!root.clientHeight)return;
    revealNotebookChange(root);
    state.pendingReveal=false;return;
  }
  const editor=state.diffEditor, changes=editor?.getLineChanges();
  if(!changes)return; // Monaco has not computed the diff yet.
  if(changes.length){
    const c=changes[0];
    const modified=editor.getModifiedEditor(), original=editor.getOriginalEditor();
    const line=(ed,n)=>Math.max(1,Math.min(ed.getModel()?.getLineCount()||1,n||1));
    modified.revealLineNearTop(line(modified,c.modifiedStartLineNumber),monaco.editor.ScrollType.Immediate);
    if(layout.sideBySide)original.revealLineNearTop(line(original,c.originalStartLineNumber),monaco.editor.ScrollType.Immediate);
  }
  state.pendingReveal=false;
}
$('all-cells').onchange=()=>{state.fullNotebook=$('all-cells').checked;renderFileDiff();};
$('raw-notebook').onclick=()=>{state.rawNotebook=!state.rawNotebook;renderFileDiff();};

function renderExplanation() {
  const ex = state.currentStep.explanation || {};
  state.recall?.setStep(state.currentStep.step_id);
  if(state.recall)renderDemo(document.getElementById('study-demo'),state.currentStep.step_id);

  document.getElementById('md').innerHTML = marked.parse(ex.markdown || '');

  const diagramEl = document.getElementById('diagram');
  diagramEl.innerHTML = '';
  if (ex.diagram) {
    const id = 'mermaid-' + Math.random().toString(36).slice(2);
    mermaid.render(id, ex.diagram)
      .then(({ svg }) => { diagramEl.innerHTML = svg; })
      .catch((err) => {
        diagramEl.innerHTML = `<pre class="error">Mermaid error: ${err.message}</pre>`;
      });
  }

  const mathEl = document.getElementById('math');
  mathEl.innerHTML = '';
  if (Array.isArray(ex.math) && ex.math.length) {
    for (const tex of ex.math) {
      const div = document.createElement('div');
      div.className = 'math-block';
      mathEl.appendChild(div);
      try {
        katex.render(tex, div, { displayMode: true, throwOnError: false });
      } catch (err) {
        div.textContent = `KaTeX error: ${err.message}`;
      }
    }
  }
}

document.getElementById('prev').onclick = () => {
  const idx = state.steps.findIndex((s) => s.step_id === state.currentStep?.step_id);
  if (idx > 0) selectStep(state.steps[idx - 1].step_id);
};
document.getElementById('next').onclick = () => {
  const idx = state.steps.findIndex((s) => s.step_id === state.currentStep?.step_id);
  if (idx >= 0 && idx < state.steps.length - 1) selectStep(state.steps[idx + 1].step_id);
};
document.addEventListener('keydown', (e) => {
  if (e.target.closest?.('button, input, select, textarea, .monaco-editor, [contenteditable]')) return;
  if (e.key === 'ArrowLeft') document.getElementById('prev').click();
  if (e.key === 'ArrowRight') document.getElementById('next').click();
});

const defaults = { code:15, explanation:16, stepsWidth:260, explanationWidth:440,
  panels:{steps:true,center:true,explanation:true}, sideBySide:true };
let layout = structuredClone(defaults);
try {
  const saved = JSON.parse(localStorage.getItem('codereplay-layout-v2') || 'null');
  if (saved) layout={...defaults,...saved,panels:{...defaults.panels,...saved.panels}};
} catch {}
const clamp=(n,min,max)=>Math.max(min,Math.min(max,n));
function saveLayout(){try{localStorage.setItem('codereplay-layout-v2',JSON.stringify(layout));}catch{}}
function applyLayout() {
  if (!Object.values(layout.panels).some(Boolean)) layout.panels.center=true;
  const app=$('app'), p=layout.panels;
  app.classList.toggle('no-code',!p.center);
  app.classList.toggle('no-explanation',!p.explanation);
  const total=app.clientWidth || window.innerWidth;
  const reserve=p.center?Math.min(300, total*.36):0;
  const sideBudget=Math.max(120,total-reserve-16);
  let left=p.steps?clamp(layout.stepsWidth,120,sideBudget):0;
  let right=p.explanation?clamp(layout.explanationWidth,180,Math.max(180,sideBudget-left)):0;
  if(p.steps&&p.explanation&&p.center&&left+right>sideBudget) left=Math.max(120,sideBudget-right);
  app.style.setProperty('--steps-width',left+'px');
  app.style.setProperty('--explanation-width',right+'px');
  for(const key of Object.keys(p)) {
    $(key).hidden=!p[key];
    document.querySelector('[data-panel="'+key+'"]').setAttribute('aria-pressed',String(p[key]));
    document.querySelector('[data-panel="'+key+'"]').disabled=p[key]&&Object.values(p).filter(Boolean).length===1;
  }
  $('resize-steps').hidden=!(p.steps&&(p.center||p.explanation));
  $('resize-explanation').hidden=!(p.center&&p.explanation);
  $('explanation-body').style.fontSize=layout.explanation+'px';
  $('notebook-view').style.fontSize=layout.code+'px';
  $('explanation-zoom').textContent=layout.explanation+'px';
  $('code-zoom').textContent=layout.code+'px';
  $('diff-layout').setAttribute('aria-pressed',String(layout.sideBySide));
  $('diff-layout').textContent=layout.sideBySide?'Side by side':'Inline diff';
  if(state.diffEditor){
    state.diffEditor.updateOptions({fontSize:layout.code,renderSideBySide:layout.sideBySide});
    state.diffEditor.getOriginalEditor().updateOptions({fontSize:layout.code});
    state.diffEditor.getModifiedEditor().updateOptions({fontSize:layout.code});
    requestAnimationFrame(()=>{if(p.center){if(!$('diff').hidden)state.diffEditor.layout();revealPendingChange();}});
  }
}
function togglePanel(key){
  if(layout.panels[key]&&Object.values(layout.panels).filter(Boolean).length===1)return;
  layout.panels[key]=!layout.panels[key];applyLayout();saveLayout();
}
function zoom(key,delta){layout[key]=clamp(layout[key]+delta,10,36);applyLayout();saveLayout();}
for(const button of document.querySelectorAll('[data-panel]'))button.onclick=()=>togglePanel(button.dataset.panel);
for(const button of document.querySelectorAll('[data-collapse]'))button.onclick=()=>togglePanel(button.dataset.collapse);
for(const button of document.querySelectorAll('[data-zoom]'))button.onclick=()=>zoom(button.dataset.zoom,Number(button.dataset.delta));
for(const button of document.querySelectorAll('[data-reset-zoom]'))button.onclick=()=>{const k=button.dataset.resetZoom;layout[k]=defaults[k];applyLayout();saveLayout();};
$('reset-layout').onclick=()=>{layout=structuredClone(defaults);applyLayout();saveLayout();};
$('diff-layout').onclick=()=>{layout.sideBySide=!layout.sideBySide;applyLayout();saveLayout();};
for(const [id,key] of [['center','code'],['explanation-body','explanation']]){
  $(id).addEventListener('wheel',e=>{if(e.ctrlKey||e.metaKey){e.preventDefault();e.stopPropagation();zoom(key,e.deltaY<0?1:-1);}}, {passive:false,capture:true});
}
for(const [id,key,direction,panel] of [['resize-steps','stepsWidth',1,'steps'],['resize-explanation','explanationWidth',-1,'explanation']]){
  const el=$(id);
  const resize=(start,delta)=>{layout[key]=clamp(start+delta*direction,120,Math.max(180,$('app').clientWidth-180));applyLayout();};
  el.addEventListener('pointerdown',e=>{
    if(e.button!==0)return;
    e.preventDefault();el.setPointerCapture(e.pointerId);
    const x=e.clientX,start=$(panel).getBoundingClientRect().width;
    document.body.classList.add('resizing');
    const move=ev=>resize(start,ev.clientX-x);
    const done=()=>{el.removeEventListener('pointermove',move);el.removeEventListener('lostpointercapture',done);document.body.classList.remove('resizing');saveLayout();};
    el.addEventListener('pointermove',move);el.addEventListener('lostpointercapture',done);
  });
  el.addEventListener('keydown',e=>{if(!['ArrowLeft','ArrowRight'].includes(e.key))return;e.preventDefault();e.stopPropagation();resize($(panel).getBoundingClientRect().width,e.key==='ArrowRight'?24:-24);saveLayout();});
}
window.addEventListener('resize',applyLayout);
applyLayout();

bootstrap().catch((err) => {
  document.body.innerHTML = `<pre class="fatal">Bootstrap failed:\n${err.stack || err.message}</pre>`;
});
