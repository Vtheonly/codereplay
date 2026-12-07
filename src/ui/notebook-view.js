/* global marked, monaco */
import { sourceDiff, contextualLines } from './notebook-lines.js';
const el=(tag,cls,text)=>{const x=document.createElement(tag);if(cls)x.className=cls;if(text!==undefined)x.textContent=text;return x;};

function markdown(source){
  const root=el('div','nb-markdown');
  // Render notebook prose but disallow executable HTML and remote embedded content.
  const doc=new DOMParser().parseFromString(marked.parse(source),'text/html');
  const allowed=new Set('P H1 H2 H3 H4 H5 H6 UL OL LI BLOCKQUOTE PRE CODE STRONG EM B I S DEL HR BR TABLE THEAD TBODY TR TH TD A SPAN DIV'.split(' '));
  for(const node of [...doc.body.querySelectorAll('*')]){
    if(!allowed.has(node.tagName)){
      if(['SCRIPT','STYLE','IFRAME','OBJECT','SVG','MATH','IMG'].includes(node.tagName))node.remove();
      else node.replaceWith(...node.childNodes);
      continue;
    }
    const href=node.getAttribute('href');
    for(const attr of [...node.attributes])node.removeAttribute(attr.name);
    if(node.tagName==='A'&&href&&/^https?:\/\//i.test(href)){node.href=href;node.target='_blank';node.rel='noopener noreferrer';}
  }
  root.append(...doc.body.childNodes);return root;
}
function tokenClass(type){
  if(/comment/.test(type))return 'comment';
  if(/string|escape/.test(type))return 'string';
  if(/keyword|control/.test(type))return 'keyword';
  if(/number/.test(type))return 'number';
  if(/operator|delimiter/.test(type))return 'operator';
  if(/type|class/.test(type))return 'type';
  return '';
}
function tokens(source,language){
  try{return monaco.editor.tokenize(source,language);}catch{return [];}
}
function highlight(text,ts){
  const code=el('code','nb-source');
  if(!ts?.length){code.textContent=text||' ';return code;}
  if(ts[0].offset>0)code.append(document.createTextNode(text.slice(0,ts[0].offset)));
  for(let i=0;i<ts.length;i++){
    const start=ts[i].offset,end=ts[i+1]?.offset??text.length;
    const span=el('span',tokenClass(ts[i].type),text.slice(start,end));code.append(span);
  }
  if(!text)code.textContent=' ';
  return code;
}
function codeBlock(rows,oldTokens,newTokens,full=false){
  const block=el('div','nb-input');
  const visible=full?rows:contextualLines(rows);
  for(const row of visible){
    if(row.kind==='gap'){
      block.append(el('div','nb-gap','⋯  '+row.count+' unchanged '+(row.count===1?'line':'lines')));continue;
    }
    const line=el('div','nb-line nb-'+row.kind);
    const marker=el('span','nb-marker',row.kind==='added'?'+':row.kind==='removed'?'−':' ');
    marker.setAttribute('aria-hidden','true');
    const number=el('span','nb-number',String(row.next??row.old??''));
    line.append(marker,number,highlight(row.text,row.kind==='removed'?oldTokens[row.old-1]:newTokens[row.next-1]));
    block.append(line);
  }
  if(!rows.length)block.append(el('div','nb-empty-input','Empty cell'));
  return block;
}
function renderCell(change,language){
  const cell=change.next||change.old;
  const article=el('article','nb-cell nb-cell-'+change.status);
  article.dataset.status=change.status;article.dataset.cellType=cell.type;
  const prompt=el('div','nb-prompt',cell.type==='code'?'In [ ]:':'');
  const body=el('div','nb-cell-body');
  const heading=el('div','nb-cell-heading');
  heading.append(el('span','nb-cell-label',(cell.type==='code'?language:cell.type)+' · Cell '+(cell.index+1)),
    el('span','nb-status',change.status==='modified'?'Edited':change.status==='added'?'Added':change.status==='deleted'?'Removed':'Unchanged'));
  body.append(heading);
  const before=change.old?.source??'',after=change.next?.source??'';
  if(cell.type==='markdown'&&change.status!=='modified'){
    body.append(markdown(change.next?after:before));
  }else{
    const rows=sourceDiff(before,after);
    const lang=cell.type==='code'?language:cell.type==='markdown'?'markdown':'plaintext';
    const ot=tokens(before,lang),nt=tokens(after,lang);
    let expanded=change.status==='unchanged';
    let preview=false;
    const holder=el('div','nb-cell-content');
    const draw=()=>{
      holder.replaceChildren(preview?markdown(change.next?after:before):codeBlock(rows,ot,nt,expanded));
    };
    if(change.status==='modified'&&contextualLines(rows).some(r=>r.kind==='gap')){
      const button=el('button','nb-text-button','Show full cell');
      button.onclick=()=>{expanded=!expanded;preview=false;button.textContent=expanded?'Show changes only':'Show full cell';draw();};
      heading.append(button);
    }
    if(cell.type==='markdown'){
      const button=el('button','nb-text-button','Preview Markdown');
      button.onclick=()=>{preview=!preview;button.textContent=preview?'Show diff':'Preview Markdown';draw();};
      heading.append(button);
    }
    draw();body.append(holder);
  }
  article.append(prompt,body);return article;
}
export function renderNotebook(root,notebook,all=false){
  root.replaceChildren();
  const rows=all?notebook.cells:notebook.cells.filter(c=>c.status!=='unchanged');
  if(!rows.length){
    const blank=el('div','nb-no-changes');
    blank.append(el('h2','','No cell source changes'),el('p','','Only notebook metadata or saved outputs changed in this step. The code is unchanged.'));
    root.append(blank);return;
  }
  const sheet=el('div','nb-sheet');
  for(const change of rows)sheet.append(renderCell(change,notebook.language));
  root.append(sheet);
}


// Scroll only the notebook pane, never the outer page or explanation pane.
export function revealNotebookChange(root){
  const cell=root.querySelector('.nb-cell:not([data-status="unchanged"])');
  if(!cell||!root.clientHeight)return false;
  const target=cell.dataset.status==='modified'
    ? cell.querySelector('.nb-added, .nb-removed')||cell
    : cell.querySelector('.nb-cell-heading')||cell;
  const top=target.getBoundingClientRect().top-root.getBoundingClientRect().top+root.scrollTop;
  const inset=Math.min(96,root.clientHeight*.15);
  root.scrollTo({top:Math.max(0,top-inset),behavior:'instant'});
  return true;
}
