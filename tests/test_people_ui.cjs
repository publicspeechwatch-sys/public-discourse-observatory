// DOM doubles exercise the shipped frontend; no browser or external API is used.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {resolve}=require('node:path');
const vm=require('node:vm');
const source=readFileSync(resolve(__dirname,'../web/app.js'),'utf8');
function element(extra={}){return Object.assign({value:'',hidden:false,textContent:'',innerHTML:'',dataset:{},events:{},addEventListener(type,fn){this.events[type]=fn;},append(){}},extra);}
async function load(nodes,lists={},data={}){
 const document={body:{dataset:{root:''}},querySelector:s=>nodes[s]||null,querySelectorAll:s=>lists[s]||[]};
 const payload={articles:[],claims:[],people:[],screenings:[],occurrences:[],versions:[],...data};
 await vm.runInNewContext(source,{document,fetch:async()=>({ok:true,json:async()=>payload}),URL,URLSearchParams,Intl,Date,setTimeout});
}
test('directory name search hides unrelated people and reports no matches',async()=>{
 const cards=[element({dataset:{personName:'卓冠廷'}}),element({dataset:{personName:'盧秀燕'}})];
 const nodes=Object.fromEntries(['#people-directory','#people-query','#people-result-count','#people-no-match'].map(s=>[s,element()]));
 await load(nodes,{'#people-directory .person-card':cards});
 assert.equal(nodes['#people-result-count'].textContent,'2 位已辨識人物');
 nodes['#people-query'].value='盧';nodes['#people-query'].events.input();
 assert.deepEqual(cards.map(c=>c.hidden),[true,false]);
 nodes['#people-query'].value='不存在的姓名';nodes['#people-query'].events.input();
 assert.equal(nodes['#people-no-match'].hidden,false);
});
test('role and status filters intersect and can be reset',async()=>{
 const entries=[element({dataset:{roles:'speaker',statuses:'尚未查核'}}),element({dataset:{roles:'target',statuses:'尚未查核'}}),element({dataset:{roles:'mentioned',statuses:''}})];
 const nodes=Object.fromEntries(['#person-records','#person-role-filter','#person-status-filter','#person-result-count','#person-no-match'].map(s=>[s,element()]));
 await load(nodes,{'.person-record':entries});
 nodes['#person-role-filter'].value='target';nodes['#person-role-filter'].events.change();
 assert.deepEqual(entries.map(e=>e.hidden),[true,false,true]);
 nodes['#person-status-filter'].value='證據不支持';nodes['#person-status-filter'].events.change();
 assert.ok(entries.every(e=>e.hidden));assert.equal(nodes['#person-no-match'].hidden,false);
 nodes['#person-role-filter'].value='';nodes['#person-status-filter'].value='';nodes['#person-role-filter'].events.change();
 assert.ok(entries.every(e=>!e.hidden));assert.equal(nodes['#person-result-count'].textContent,'3 筆相關報導');
});
test('homepage person filter preserves unidentified reports as a separate choice',async()=>{
 const nodes=Object.fromEntries(['#records','#source-filter','#person-filter','#load-more','#source-summary'].map(s=>[s,element()]));
 const articles=[{id:'a',event_id:'ea',title:'人物相關報導',kind:'news',source_name:'測試來源',excerpt:'節錄'},{id:'b',event_id:'eb',title:'尚待辨識的報導',kind:'news',source_name:'測試來源',excerpt:'節錄'}];
 await load(nodes,{}, {articles,status:{source_health:[]},people:[{id:'p',records:[{article_id:'a'}]}]});
 assert.match(nodes['#records'].innerHTML,/人物相關報導/);assert.match(nodes['#records'].innerHTML,/尚待辨識的報導/);
 nodes['#person-filter'].value='p';nodes['#person-filter'].events.change();
 assert.match(nodes['#records'].innerHTML,/人物相關報導/);assert.doesNotMatch(nodes['#records'].innerHTML,/尚待辨識的報導/);
 nodes['#person-filter'].value='unidentified';nodes['#person-filter'].events.change();
 assert.doesNotMatch(nodes['#records'].innerHTML,/人物相關報導/);assert.match(nodes['#records'].innerHTML,/尚待辨識的報導/);
});
test('ordinary archived reports and pending screenings remain distinct in person filters',async()=>{
 const entries=[element({dataset:{roles:'speaker',statuses:'',routing:'archive_only'}}),element({dataset:{roles:'mentioned',statuses:'',routing:'pending'}}),element({dataset:{roles:'target',statuses:'尚未查核',routing:'factual'}})];
 const nodes=Object.fromEntries(['#person-records','#person-role-filter','#person-status-filter','#person-routing-filter','#person-result-count','#person-no-match'].map(s=>[s,element()]));
 await load(nodes,{'.person-record':entries});
 nodes['#person-routing-filter'].value='archive_only';nodes['#person-routing-filter'].events.change();
 assert.deepEqual(entries.map(e=>e.hidden),[false,true,true]);
 nodes['#person-status-filter'].value='尚未查核';nodes['#person-status-filter'].events.change();
 assert.ok(entries.every(e=>e.hidden));
 nodes['#person-status-filter'].value='';nodes['#person-routing-filter'].value='pending';nodes['#person-routing-filter'].events.change();
 assert.deepEqual(entries.map(e=>e.hidden),[true,false,true]);
 nodes['#person-role-filter'].value='speaker';nodes['#person-role-filter'].events.change();
 assert.equal(nodes['#person-no-match'].hidden,false);
 nodes['#person-role-filter'].value='';nodes['#person-routing-filter'].value='';nodes['#person-routing-filter'].events.change();
 assert.ok(entries.every(e=>!e.hidden));
});
test('routine reports render as archived information rather than missing context',async()=>{
 const nodes=Object.fromEntries(['#records','#source-filter','#load-more','#source-summary'].map(s=>[s,element()]));
 const articles=[{id:'a',event_id:'ea',title:'活動資訊',kind:'news',source_name:'測試來源',excerpt:'節錄'}];
 await load(nodes,{}, {articles,status:{source_health:[]},screenings:[{article_id:'a',is_current:true,classification:'routine_report',classification_label:'一般報導，僅歸檔'}]});
 assert.match(nodes['#records'].innerHTML,/初篩：一般報導，僅歸檔/);
 assert.doesNotMatch(nodes['#records'].innerHTML,/待補充脈絡|非事實主張/);
});
test('historical factual triage is shown as awaiting extraction rather than archived',async()=>{
 const nodes=Object.fromEntries(['#records','#source-filter','#load-more','#source-summary'].map(s=>[s,element()]));
 const articles=[{id:'a',current_hash:'v',event_id:'ea',title:'歷史新聞',kind:'news',source_name:'測試來源',excerpt:'節錄'}];
 await load(nodes,{}, {articles,status:{source_health:[]},article_triage:[{article_id:'a',version_hash:'v',classification:'requires_check',classification_label:'需查核，保留主張擷取'}]});
 assert.match(nodes['#records'].innerHTML,/初步分流：需查核，保留主張擷取/);
 assert.doesNotMatch(nodes['#records'].innerHTML,/一般報導，僅歸檔|非事實主張/);
});
