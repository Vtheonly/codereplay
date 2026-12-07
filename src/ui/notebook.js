// Presentation only: never mutate the Git blobs or the replay manifest.
function parse(raw) {
  if (raw == null || raw === '') return { cells: [], language: null };
  const nb = JSON.parse(raw);
  if (!Array.isArray(nb.cells)) throw new Error('Notebook does not contain a cells array');
  const language = nb.metadata?.language_info?.name || nb.metadata?.kernelspec?.language || 'python';
  return { language, cells: nb.cells.map((cell, index) => ({
    id: typeof cell.id === 'string' && cell.id ? cell.id : null,
    type: cell.cell_type || 'raw',
    source: Array.isArray(cell.source) ? cell.source.join('') : String(cell.source ?? ''),
    index,
  })) };
}

export function notebookDiff(before, after) {
  const old = parse(before), next = parse(after);
  const a = old.cells, b = next.cells, matches = new Map(), used = new Set();
  // Stable Jupyter cell IDs win, even if a cell moved.
  const oldIds = new Map(a.filter(c => c.id).map(c => [c.id, c.index]));
  for (const c of b) {
    const i = c.id ? oldIds.get(c.id) : undefined;
    if (i !== undefined && !used.has(i)) { matches.set(c.index, i); used.add(i); }
  }
  const ai = a.filter(c => !used.has(c.index)), bi = b.filter(c => !matches.has(c.index));
  const compatible = (x,y) => !x.id || !y.id;
  const equal = (x,y) => compatible(x,y) && x.type === y.type && x.source === y.source;
  // LCS preserves unchanged anchors in older notebooks lacking stable IDs.
  // For very large notebooks fall back to a linear ordered scan to bound memory.
  const anchors = [];
  if (ai.length * bi.length <= 1000000) {
    const dp = Array.from({length:ai.length+1}, () => new Uint32Array(bi.length+1));
    for (let i=ai.length-1;i>=0;i--) for (let j=bi.length-1;j>=0;j--)
      dp[i][j] = equal(ai[i],bi[j]) ? 1+dp[i+1][j+1] : Math.max(dp[i+1][j],dp[i][j+1]);
    for(let i=0,j=0;i<ai.length && j<bi.length;) {
      if(equal(ai[i],bi[j])) { anchors.push([i++,j++]); }
      else if(dp[i+1][j]>=dp[i][j+1]) i++; else j++;
    }
  } else {
    let i=0;
    for(let j=0;j<bi.length;j++) {
      if(i<ai.length && equal(ai[i],bi[j])) anchors.push([i++,j]);
    }
  }
  function pair(x,y) { matches.set(y.index,x.index); used.add(x.index); }
  let pi=-1,pj=-1;
  for(const [i,j] of [...anchors,[ai.length,bi.length]]) {
    // Within a gap, pair edited cells by type, in order; unmatched cells are adds/deletes.
    let k=pi+1;
    for(let l=pj+1;l<j;l++) {
      while(k<i && (!compatible(ai[k],bi[l]) || ai[k].type!==bi[l].type)) k++;
      if(k<i) pair(ai[k++],bi[l]);
    }
    if(i<ai.length && j<bi.length) pair(ai[i],bi[j]);
    pi=i;pj=j;
  }
  const rows=b.map(c=>{
    const i=matches.get(c.index), prev=i===undefined?null:a[i];
    return { old:prev, next:c, status:!prev?'added':prev.type!==c.type||prev.source!==c.source?'modified':'unchanged' };
  });
  // Insert deleted cells near their original successor, not after every live cell.
  for(const c of a) if(!used.has(c.index)) {
    const at=rows.findIndex(r=>r.old && r.old.index>c.index);
    rows.splice(at<0?rows.length:at,0,{old:c,next:null,status:'deleted'});
  }
  return { language:next.language || old.language || 'python', cells:rows };
}
