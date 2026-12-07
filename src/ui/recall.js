// APDS-only practice mode; progress stays in the learner's browser.
const KEY='codereplay-apds-recall-v1';
const node=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;};
export function createRecall(root,cards){
  let marks={};try{marks=JSON.parse(localStorage.getItem(KEY)||'{}')||{};}catch{}
  let step=1,scope='step',missed=false,index=0,revealed=false,queue=[];
  const save=()=>{try{localStorage.setItem(KEY,JSON.stringify(marks));}catch{}};
  const candidates=()=>cards.filter(c=>(scope==='all'||c.step===step)&&(!missed||marks[c.id]!=='known'));
  function rebuild(){queue=candidates().sort((a,b)=>(marks[a.id]==='known')-(marks[b.id]==='known'));index=0;revealed=false;draw();}
  function button(label,fn,disabled=false){const b=node('button','recall-button',label);b.disabled=disabled;b.onclick=fn;return b;}
  function draw(){
    root.replaceChildren();const title=node('h3','','Recall practice');root.append(title);
    const opts=node('div','recall-actions');opts.append(button('This step',()=>{scope='step';rebuild();},scope==='step'),button('All homework',()=>{scope='all';rebuild();},scope==='all'),button(missed?'Show all':'Review weak cards',()=>{missed=!missed;rebuild();}));
    root.append(opts);
    const total=cards.filter(c=>scope==='all'||c.step===step);
    root.append(node('p','recall-progress',total.filter(c=>marks[c.id]==='known').length+' / '+total.length+' mastered · '+(queue.length?(index+1)+' / '+queue.length:'0 remaining')));
    const c=queue[index];if(!c){root.append(node('p','','No remaining cards in this selection. Switch scope or show all.'));return;}
    const card=node('div','recall-card');card.append(node('div','recall-step','Step '+c.step+' · '+(marks[c.id]||'unseen')),node('p','recall-question',c.q));
    if(revealed){card.append(node('p','recall-answer',c.a));const rate=node('div','recall-actions');rate.append(button('Review again',()=>rateCard('missed')),button('Known ✓',()=>rateCard('known')));card.append(rate);}else card.append(button('Reveal answer',()=>{revealed=true;draw();}));
    root.append(card);const nav=node('div','recall-actions');nav.append(button('Previous card',()=>move(-1),index===0),button('Next card',()=>move(1),index>=queue.length-1));root.append(nav);
  }
  function move(delta){index=Math.max(0,Math.min(queue.length-1,index+delta));revealed=false;draw();}
  function rateCard(status){const c=queue[index];marks[c.id]=status;save();if(missed&&status==='known'){queue.splice(index,1);index=Math.max(0,Math.min(index,queue.length-1));revealed=false;draw();}else move(index<queue.length-1?1:0);}
  return {setStep(id){step=id;if(scope==='step')rebuild();else draw();}};
}
