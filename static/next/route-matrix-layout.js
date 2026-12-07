'use strict';
globalThis.RouteMatrixLayout = {
  layout(nodes, edges) {
    const cols = [...new Set(nodes.map(n => n.route))];
    if(nodes.some(n=>n.id.startsWith('step-'))){
      const positions=new Map();let maxRow=0;
      for(const n of nodes){const row=n.kind==='route'?0:n.row||1;maxRow=Math.max(maxRow,row);positions.set(n.id,{x:40+cols.indexOf(n.route)*330,y:65+row*165,w:278,h:112});}
      return {positions,edges,width:Math.max(560,cols.length*330+40),height:Math.max(370,130+(maxRow+1)*165)};
    }
    const rows = new Map(); const positions = new Map();
    for (const n of nodes) {
      const row = rows.get(n.route) || 0;
      positions.set(n.id, {x: 40 + nodes.indexOf(n)*330, y: 120, w: 278, h: 112});
      rows.set(n.route, row+1);
    }
    return {positions, edges, width: Math.max(560,nodes.length*330+40), height: Math.max(370,...[...rows.values()].map(n=>n*166+35))};
  }
};
