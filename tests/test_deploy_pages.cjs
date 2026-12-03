'use strict';
const {test}=require('node:test');const assert=require('node:assert/strict');const deploy=require('../scripts/deploy_pages.cjs');
function fixture(){
 const calls=[],outputs={};const context={repo:{owner:'test',repo:'site'},runId:123,sha:'abc'};
 const artifact={id:456,name:'github-pages',expired:false,workflow_run:{id:123,head_sha:'abc'}};
 const core={getIDToken:async()=>{calls.push('oidc');return 'PRIVATE_TEST_TOKEN';},setSecret:s=>calls.push('masked'),setOutput:(k,v)=>outputs[k]=v,info:()=>{}};
 const github={rest:{actions:{getArtifact:async args=>{calls.push(['artifact',args.artifact_id]);return {data:artifact};}}},request:async(route,args)=>{calls.push([route,args]);return {data:route.startsWith('POST')?{id:789,page_url:'https://example.org/'}:{status:'succeed'}};}};
 return {calls,outputs,context,artifact,core,github,artifactId:'456',sleep:async()=>{}};
}
test('publishes the exact uploaded artifact without listing ambiguous metadata',async()=>{
 const f=fixture();await deploy(f);assert.equal(f.outputs.status,'succeed');assert.equal(f.outputs.page_url,'https://example.org/');assert.ok(f.calls.includes('masked'));
 const creation=f.calls.find(c=>Array.isArray(c)&&c[0].startsWith('POST'));
 assert.equal(creation[1].artifact_id,'456');assert.equal(creation[1].pages_build_version,'abc');
});
test('rejects artifacts from another run or commit before requesting OIDC',async()=>{
 for(const change of [{id:999,head_sha:'abc'},{id:123,head_sha:'other'}]){const f=fixture();f.artifact.workflow_run=change;await assert.rejects(deploy(f),/does not match/);assert.ok(!f.calls.includes('oidc'));}
});
test('retries transient artifact visibility errors before publishing',async()=>{
 const f=fixture();let count=0;f.github.rest.actions.getArtifact=async()=>{if(count++<2)throw {status:404};return {data:f.artifact};};await deploy(f);assert.equal(count,3);assert.equal(f.outputs.status,'succeed');
});
test('terminal Pages failures are not reported as success',async()=>{
 const f=fixture();f.github.request=async route=>({data:route.startsWith('POST')?{id:789}:{status:'deployment_content_failed'}});
 await assert.rejects(deploy(f),/deployment_content_failed/);assert.equal(f.outputs.status,undefined);
});
