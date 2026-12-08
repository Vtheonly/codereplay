// Small, independent learning examples; never execute or alter the source notebook.
const num=(label,value,min,max,step=1)=>({label,value,min,max,step});
const fmt=n=>Number.isFinite(n)?Number(n.toFixed(2)).toString():'undefined';
const pct=n=>Number.isFinite(n)?(100*n).toFixed(2)+'%':'undefined';
const definitions={
  16:{title:'IQR fences',inputs:[num('Q1',20,0,100),num('Q3',40,0,100)],solve:([a,b])=>b<a?'Q3 must be at least Q1.':'IQR '+fmt(b-a)+' · Lower fence '+fmt(a-1.5*(b-a))+' · Upper fence '+fmt(b+1.5*(b-a))},
  6:{title:'Mean versus median',inputs:[num('Fifth observation (other values: 20, 22, 24, 26)',100,0,200)],solve:([x])=>{const a=[20,22,24,26,x].sort((a,b)=>a-b);return 'Mean '+fmt(a.reduce((s,v)=>s+v,0)/5)+' · Median '+a[2];}},
  17:{title:'Feature engineering',inputs:[num('Siblings / spouses',2,0,8),num('Parents / children',1,0,6)],solve:([a,b])=>'FamilySize = '+a+' + '+b+' + 1 = '+(a+b+1)+' · IsAlone = '+(a+b===0?1:0)},
  18:{title:'One-hot encoding',inputs:[num('Port: 0=C, 1=Q, 2=S',0,0,2),num('drop_first (0=False, 1=True)',1,0,1)],solve:([port,drop])=>['C','Q','S'][port]+': '+(drop?'Q='+Number(port===1)+', S='+Number(port===2):'C='+Number(port===0)+', Q='+Number(port===1)+', S='+Number(port===2))},
  15:{title:'Train/test split',inputs:[num('test_size',.20,.05,.50,.05)],solve:([size])=>{const test=Math.ceil(891*size);return 'Train: '+(891-test)+' · Test: '+test+' · Total: 891';}},
  19:{title:'Sigmoid probability',inputs:[num('Weighted score z',1.5,-8,8,.1)],solve:([z])=>{const p=1/(1+Math.exp(-z));return 'P(survived) = '+pct(p)+' · predicted class '+Number(p>=.5);},graph:([z])=>({fn:x=>1/(1+Math.exp(-x)),xmin:-8,xmax:8,ymax:1,x:z})},
  20:{title:'Confusion matrix metrics',inputs:[num('True positive',49,0,200),num('True negative',98,0,200),num('False positive',12,0,200),num('False negative',20,0,200)],solve:([tp,tn,fp,fn])=>'Accuracy '+pct((tp+tn)/(tp+tn+fp+fn))+' · Precision '+pct(tp/(tp+fp))+' · Recall '+pct(tp/(tp+fn))+' · F1 '+pct(2*tp/(2*tp+fp+fn))},
};
const points=[[1,2,0],[2,4,0],[3,3,0],[3,6,1],[4,5,1],[5,4,1],[6,2,0],[7,6,1],[9,8,1]];
function neighbors(x,y){return points.map(([a,b,c])=>({a,b,c,d:Math.hypot(a-x,b-y)})).sort((p,q)=>p.d-q.d);}
const svgNS='http://www.w3.org/2000/svg';
function element(tag,attrs={}){const e=document.createElementNS(svgNS,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);return e;}
function graph(root,g){
  const svg=element('svg',{viewBox:'0 0 320 150',role:'img','aria-label':'Function curve and selected value'});
  const px=x=>30+270*(x-g.xmin)/(g.xmax-g.xmin),py=y=>126-110*y/g.ymax;
  svg.append(element('path',{d:'M30 16 V126 H300',stroke:'#94a3b8',fill:'none'}));
  let d='';for(let i=0;i<=100;i++){const x=g.xmin+(g.xmax-g.xmin)*i/100;d+=(i?' L':'M')+px(x)+' '+py(g.fn(x));}
  svg.append(element('path',{d,stroke:'#83c5ef','stroke-width':2,fill:'none'}),element('circle',{cx:px(g.x),cy:py(g.fn(g.x)),r:4,fill:'#f1c978'}));
  root.append(svg);
}
function plotKnn(root,[k,x,y]){
  const svg=element('svg',{viewBox:'0 0 320 220',role:'img','aria-label':'Synthetic nearest-neighbor scatter plot'});
  const px=x=>32+25*x,py=y=>194-17*y;
  svg.append(element('path',{d:'M32 24 V194 H282',stroke:'#94a3b8',fill:'none'}));
  for(const p of neighbors(x,y).slice(0,k))svg.append(element('line',{x1:px(x),y1:py(y),x2:px(p.a),y2:py(p.b),stroke:'#7b8794','stroke-dasharray':'4 3'}));
  for(const [a,b,c] of points)svg.append(element('circle',{cx:px(a),cy:py(b),r:5,fill:c?'#64c695':'#eb929a'}));
  svg.append(element('circle',{cx:px(x),cy:py(y),r:7,fill:'#f1c978',stroke:'#fff'}));root.append(svg);
}
export function renderDemo(root,id){
  root.replaceChildren();const def=definitions[id];root.hidden=!def;if(!def)return;
  const heading=document.createElement('h3');heading.textContent=def.title;root.append(heading);
  const note=document.createElement('p');note.className='demo-note';note.textContent='Change the inputs and explain the result before memorizing the function.';root.append(note);
  const controls=def.inputs.map(({label,value,min,max,step})=>{
    const wrap=document.createElement('label');wrap.className='demo-control';const text=document.createElement('span');text.textContent=label;
    const out=document.createElement('output');out.textContent=value;
    const input=document.createElement('input');input.type='range';input.min=min;input.max=max;input.step=step;input.value=value;
    wrap.append(text,out,input);root.append(wrap);return {input,out,value};
  });
  const result=document.createElement('div');result.className='demo-result';result.setAttribute('aria-live','polite');root.append(result);
  const chart=document.createElement('div');chart.className='demo-chart';root.append(chart);
  function update(){const v=controls.map(c=>{c.out.textContent=c.input.value;return Number(c.input.value);});result.textContent=def.solve(v);chart.replaceChildren();if(def.graph)graph(chart,def.graph(v));if(def.knn)plotKnn(chart,v);}
  for(const c of controls)c.input.addEventListener('input',update);
  const reset=document.createElement('button');reset.textContent='Reset example';reset.onclick=()=>{for(const c of controls)c.input.value=c.value;update();};root.append(reset);update();
}
