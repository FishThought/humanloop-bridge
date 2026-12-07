'use strict';
globalThis.BridgeAPI = {
  async request(path, body, method) {
    const token = localStorage.getItem('hlb_token') || '';
    const httpMethod = method || (body === undefined ? 'GET' : 'POST');
    const r = await fetch(path, {method: httpMethod, headers:{'Content-Type':'application/json',...(token?{'X-HLB-Token':token}:{})}, ...(body===undefined?{}:{body:JSON.stringify(body)})});
    const data=await r.json(); if(!r.ok){const error=new Error(data.error || `HTTP ${r.status}`);error.status=r.status;error.data=data;throw error;} return data;
  }
};
