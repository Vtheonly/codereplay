// Source-only line alignment. Keep original notebook bytes outside the presentation layer.
const lines = text => text === '' ? [] : text.replace(/\r\n/g,'\n').split('\n').filter((s,i,a)=>i!==a.length-1 || s!=='');
export function sourceDiff(before,after) {
  const a=lines(before), b=lines(after), out=[];
  const push=(kind,i,j)=>out.push({kind,old:i==null?null:i+1,next:j==null?null:j+1,text:i==null?b[j]:a[i]});
  let start=0;
  while(start<a.length&&start<b.length&&a[start]===b[start]) {push('same',start,start);start++;}
  let endA=a.length,endB=b.length;
  while(endA>start&&endB>start&&a[endA-1]===b[endB-1]) {endA--;endB--;}
  const m=endA-start,n=endB-start;
  if(m*n<=1000000){
    const dp=Array.from({length:m+1},()=>new Uint32Array(n+1));
    for(let i=m-1;i>=0;i--)for(let j=n-1;j>=0;j--)dp[i][j]=a[start+i]===b[start+j]?1+dp[i+1][j+1]:Math.max(dp[i+1][j],dp[i][j+1]);
    let i=0,j=0;
    while(i<m||j<n){
      if(i<m&&j<n&&a[start+i]===b[start+j]){push('same',start+i++,start+j++);}
      else if(i<m&&(j===n||dp[i+1][j]>=dp[i][j+1]))push('removed',start+i++,null);
      else push('added',null,start+j++);
    }
  }else{
    for(let i=start;i<endA;i++)push('removed',i,null);
    for(let j=start;j<endB;j++)push('added',null,j);
  }
  for(let i=endA,j=endB;i<a.length;i++,j++)push('same',i,j);
  return out;
}
export function contextualLines(rows,context=2){
  const keep=new Uint8Array(rows.length);
  for(let i=0;i<rows.length;i++)if(rows[i].kind!=='same')
    for(let j=Math.max(0,i-context);j<=Math.min(rows.length-1,i+context);j++)keep[j]=1;
  const visible=[];
  for(let i=0;i<rows.length;){
    if(keep[i]){visible.push(rows[i++]);continue;}
    const start=i;while(i<rows.length&&!keep[i])i++;
    visible.push({kind:'gap',count:i-start});
  }
  return visible;
}
