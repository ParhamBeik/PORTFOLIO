import http from "node:http"; import fs from "node:fs"; import path from "node:path";
const T={".js":"text/javascript",".css":"text/css",".html":"text/html",".woff2":"font/woff2",".svg":"image/svg+xml",".json":"application/json",".png":"image/png"};
for (const [port,dir,api] of [[5201,"/tmp/dist-after",8000],[5200,"/tmp/dist-before",8000]])
http.createServer((q,r)=>{const u=q.url.split("?")[0];
 if(u.startsWith("/api")){const p=http.request({port:api,path:q.url,method:q.method,headers:{...q.headers,host:"localhost:"+api,...(q.headers.origin?{origin:"http://localhost:5173",referer:"http://localhost:5173/"}:{})}},(a)=>{r.writeHead(a.statusCode,a.headers);a.pipe(r)});p.on("error",()=>{r.writeHead(502);r.end()});return q.pipe(p)}
 let f=path.join(dir,u); if(!fs.existsSync(f)||fs.statSync(f).isDirectory())f=path.join(dir,"index.html");
 r.writeHead(200,{"content-type":T[path.extname(f)]||"application/octet-stream"});fs.createReadStream(f).pipe(r)}).listen(port);
