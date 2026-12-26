import json, io, base64

base = r'D:/anyworkspace/python/Flower_engine/output/4acb9819-fafd-4753-89bc-00d49f4d1296'
docx = base + '/stage3/NetworkClaw——面向拓扑图理解的轻量级系统设计-初稿.docx'
b64 = base64.b64encode(io.open(docx, 'rb').read()).decode('ascii')
fname = 'NetworkClaw——面向拓扑图理解的轻量级系统设计-初稿.docx'

js = (
    "var w=document.querySelectorAll('iframe')[3].contentWindow;\n"
    "var b64='" + b64 + "';\n"
    "var bin=atob(b64); var arr=new Uint8Array(bin.length);\n"
    "for(var i=0;i<bin.length;i++){arr[i]=bin.charCodeAt(i);}\n"
    "var f=new File([arr],'" + fname + "',{type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document'});\n"
    "w.webUploader.addFile(f);\n"
    "JSON.stringify({added:true,name:f.name,size:f.size});"
)

io.open(base + '/eval_tmp.json', 'w', encoding='utf-8').write(
    json.dumps({'js': js}, ensure_ascii=False)
)
print('b64 len', len(b64), 'js len', len(js))
