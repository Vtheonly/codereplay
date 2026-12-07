import { describe, it, expect } from 'vitest';
import { notebookDiff } from '../../src/ui/notebook.js';
const nb=(cells,meta={})=>JSON.stringify({cells,metadata:{language_info:{name:'python'},...meta}});
const cell=(source,id,type='code',extra={})=>({cell_type:type,source,id,...extra});
describe('notebook cell source diffs',()=>{
  it('uses cell IDs and ignores outputs and metadata',()=>{
    const a=nb([cell(['x = 1\n'],'a','code',{outputs:[1]}),cell('# Lesson','b','markdown')]);
    const b=nb([cell('x = 2\n','a','code',{outputs:[2]}),cell('# Lesson','b','markdown',{metadata:{foo:1}})]);
    const r=notebookDiff(a,b);
    expect(r.language).toBe('python');
    expect(r.cells.map(c=>c.status)).toEqual(['modified','unchanged']);
    expect(r.cells[0].old.source).toBe('x = 1\n');
    expect(r.cells[0].next.source).toBe('x = 2\n');
  });
  it('handles additions, removals and missing notebooks',()=>{
    const a=nb([cell('a','a'),cell('b','b')]), b=nb([cell('b','b'),cell('c','c')]);
    expect(notebookDiff(a,b).cells.map(c=>c.status)).toEqual(['deleted','unchanged','added']);
    expect(notebookDiff(null,b).cells.map(c=>c.status)).toEqual(['added','added']);
    expect(notebookDiff(a,null).cells.map(c=>c.status)).toEqual(['deleted','deleted']);
  });
  it('aligns older notebooks using unchanged source anchors',()=>{
    const a=nb([cell('a'),cell('b'),cell('c')]);
    const b=nb([cell('new',null,'markdown'),cell('a'),cell('b edited'),cell('c')]);
    expect(notebookDiff(a,b).cells.map(c=>c.status)).toEqual(['added','unchanged','modified','unchanged']);
  });
  it('does not report JSON serialization changes as edits',()=>{
    const a=nb([cell(['print(1)\n'],'a','code',{execution_count:1,outputs:[1]})]);
    const b=nb([cell('print(1)\n','a','code',{execution_count:2,outputs:[2]})]);
    expect(notebookDiff(a,b).cells[0].status).toBe('unchanged');
  });
  it('rejects malformed notebook data instead of silently treating it as empty',()=>{
    expect(()=>notebookDiff('{"foo":1}',null)).toThrow();
  });
});


import { sourceDiff, contextualLines } from '../../src/ui/notebook-lines.js';
describe('notebook inline line diff',()=>{
  it('shows only changed lines and short context by default',()=>{
    const before=Array.from({length:30},(_,i)=>'line '+i).join('\n');
    const after=before.replace('line 15\n','changed\n');
    const result=sourceDiff(before,after);
    expect(result.filter(r=>r.kind==='added').map(r=>r.text)).toEqual(['changed']);
    expect(result.filter(r=>r.kind==='removed').map(r=>r.text)).toEqual(['line 15']);
    const visible=contextualLines(result);
    expect(visible.filter(r=>r.kind==='gap')).toHaveLength(2);
    expect(visible.filter(r=>r.kind==='same')).toHaveLength(4);
  });
  it('keeps every line in a new cell',()=>{
    expect(contextualLines(sourceDiff('','a\nb\n')).map(r=>r.kind)).toEqual(['added','added']);
  });
  it('preserves indentation and internal blank lines',()=>{
    expect(sourceDiff('','def f():\n\n    return 1\n').map(r=>r.text)).toEqual(['def f():','','    return 1']);
  });
});
