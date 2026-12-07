'use strict';
// Retry retains the exact old fence/body, even if a poll observed a new revision.
globalThis.HLBPendingWrites = (() => {
 const pending = new Map();
 const canonical = x => x === null || typeof x !== 'object' ? JSON.stringify(x) : Array.isArray(x) ? '['+x.map(canonical).join(',')+']' : '{'+Object.keys(x).sort().map(k=>JSON.stringify(k)+':'+canonical(x[k])).join(',')+'}';
 async function send(api,path,body) {
  const logical = Object.fromEntries(Object.entries(body).filter(([k])=>!['request_id','decision_id','binding_revision','expected_binding_revision'].includes(k)));
  const key = path+'\n'+canonical(logical);
  let storageKey=null,saved=null;
  try{
   if(crypto.subtle){
    const bytes=new TextEncoder().encode(key),hash=await crypto.subtle.digest('SHA-256',bytes);
    storageKey='hlb.pending.'+Array.from(new Uint8Array(hash)).map(x=>x.toString(16).padStart(2,'0')).join('');
    saved=JSON.parse(sessionStorage.getItem(storageKey)||'null');
   }
  }catch{}
  let record=pending.get(key);
  if(!record){
   const request=saved?.request_id||body.request_id||body.decision_id||crypto.randomUUID();
   record={...body,...(saved||{}),request_id:request};
   if(path.endsWith('/workflow/decide'))record.decision_id=request;
   pending.set(key,record);
   try{if(storageKey)sessionStorage.setItem(storageKey,JSON.stringify(Object.fromEntries(Object.entries(record).filter(([k])=>['request_id','decision_id','binding_revision','expected_binding_revision'].includes(k)))));}catch{}
  }
  try{
   const result=await api(path,record);
   pending.delete(key);try{if(storageKey)sessionStorage.removeItem(storageKey);}catch{}return result;
  }catch(error){
   // Explicit rejection is different from an unknown transport outcome. Failed
   // staged builds keep their accepted request ID and resume that same build.
   if(error.status>=400&&error.status<500&&error.data?.status!=='failed'&&!error.data?.operation){pending.delete(key);try{if(storageKey)sessionStorage.removeItem(storageKey);}catch{}}
   throw error;
  }
 }
 return {send,pendingCount:()=>pending.size};
})();
