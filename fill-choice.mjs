const SPACE_NAME='chaoxing-homework'; const PAGE_LABEL='p1';
const task = await taskSpace(SPACE_NAME);
const page = task.page(PAGE_LABEL);
const answers = globalThis.__cxArgs; // ['A','B',...] 按题序

const result = await page.evaluate((ans)=>{
  const containers=[...document.querySelectorAll('.TiMu, .questionLi')];
  const log=[];
  containers.forEach((c,i)=>{
    const want=ans[i];
    const radios=[...c.querySelectorAll('input[type=radio]')];
    const hit=radios.find(r=>r.value===want);
    if(hit){ hit.click(); log.push((i+1)+':'+want+' ok'); }
    else log.push((i+1)+':'+want+' MISSING');
  });
  const checked=[...document.querySelectorAll('.TiMu input[type=radio]:checked, .questionLi input[type=radio]:checked')].map(r=>r.name+'='+r.value);
  return {log, checkedCount:checked.length, checked};
}, answers);
console.log(JSON.stringify(result,null,1).slice(0,6000));
