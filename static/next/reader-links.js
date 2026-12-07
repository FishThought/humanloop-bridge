/* Navigation to registered read models only; never starts or binds a task. */
;(function(scope){
 const cache=new Map()
 scope.ReaderLinks={mount(api,tid){
  const root=document.createElement('nav');root.className='reader-direct-links';root.textContent='正在核对受信阅读源…'
  let item=cache.get(tid)
  if(!item||Date.now()-item.at>5000){item={at:Date.now(),promise:api('/api/tasks/'+encodeURIComponent(tid)+'/reader-links')};cache.set(tid,item)}
  item.promise.then(result=>{
   root.replaceChildren()
   for(const link of result.links){
    if(!/^[A-Za-z0-9_-]{1,80}$/.test(link.source_id))continue
    const a=document.createElement('a');a.textContent='查看过程与解释 →';a.href='/reader?source='+encodeURIComponent(link.source_id);a.target='_blank';a.rel='noopener';root.append(a)
    if(link.available&&link.study_eligibility?.learning_mode==='eligible_verified'){
     const study=document.createElement('a');study.textContent='进入复盘学习 →（4-C未启用）';study.href=a.href+'#view=pivots&goal=review_study';study.target='_blank';study.rel='noopener';root.append(study)
    }
   }
   if(!root.children.length)root.textContent='尚未绑定受信阅读源；不自动创建录像、任务或模型作业。'
  }).catch(()=>{cache.delete(tid);root.textContent='受信阅读源暂不可用；不影响任务控制。'})
  return root
 }}
})(globalThis)
