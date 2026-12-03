// Deploy the exact uploaded artifact through the same Pages/OIDC API as deploy-pages.
'use strict';
module.exports=async function deployPages({github,core,context,artifactId,sleep=ms=>new Promise(r=>setTimeout(r,ms)),timeoutMs=600000}){
 if(!/^\d+$/.test(String(artifactId)))throw new Error('Missing uploaded website artifact ID');
 const repo={owner:context.repo.owner,repo:context.repo.repo};
 let artifact;
 for(let attempt=0;attempt<6;attempt++){
  try{artifact=(await github.rest.actions.getArtifact({...repo,artifact_id:Number(artifactId)})).data;break;}
  catch(error){if(![404,429,500,502,503,504].includes(error.status)||attempt===5)throw new Error('Uploaded website artifact metadata unavailable');await sleep(5000);}
 }
 if(artifact.name!=='github-pages'||artifact.expired||artifact.workflow_run?.id!==context.runId||artifact.workflow_run?.head_sha!==context.sha)throw new Error('Website artifact does not match this workflow and commit');
 const token=await core.getIDToken();core.setSecret(token);
 let created;
 try{created=(await github.request('POST /repos/{owner}/{repo}/pages/deployments',{...repo,artifact_id:Number(artifact.id),pages_build_version:context.sha,oidc_token:token})).data;}
 catch(error){throw new Error('Pages deployment request failed: HTTP '+(error.status||'unavailable'));}
 const deploymentId=created.id||created.status_url?.split('/').pop()||context.sha;
 const finalErrors=new Set(['deployment_failed','deployment_perms_error','deployment_content_failed','deployment_cancelled','deployment_lost']);
 const started=Date.now();let failures=0;
 while(Date.now()-started<timeoutMs){
  await sleep(5000);
  let status;
  try{status=(await github.request('GET /repos/{owner}/{repo}/pages/deployments/{deploymentId}',{...repo,deploymentId})).data.status;failures=0;}
  catch(error){if(++failures>=5)break;continue;}
  if(status==='succeed'){core.setOutput('status','succeed');core.setOutput('page_url',created.page_url);core.info('Published the verified website artifact');return;}
  if(finalErrors.has(status))throw new Error('Pages deployment failed: '+status);
 }
 try{await github.request('POST /repos/{owner}/{repo}/pages/deployments/{deploymentId}/cancel',{...repo,deploymentId});}catch{}
 throw new Error('Pages deployment status timed out');
};
