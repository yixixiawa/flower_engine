import json, io

base = r'D:/anyworkspace/python/Flower_engine/output/4acb9819-fafd-4753-89bc-00d49f4d1296'
d = json.load(io.open(base + '/form_fields.json', encoding='utf-8'))

js = (
    "var w=document.querySelectorAll('iframe')[3].contentWindow; var $J=w.$;\n"
    "var f=" + json.dumps(d, ensure_ascii=False) + ";\n"
    "$J('#chuanxindianTxt').textbox('setValue',f.innovation);\n"
    "$J('#zhongwenzhaiyaoTxt').textbox('setValue',f.abstract_cn);\n"
    "$J('#yingwenzhaiyaoTxt').textbox('setValue',f.abstract_en);\n"
    "$J('#othersTxt').textbox('setValue',f.other);\n"
    "JSON.stringify({cx:$J('#chuanxindianTxt').textbox('getValue').length,"
    "zw:$J('#zhongwenzhaiyaoTxt').textbox('getValue').length,"
    "yw:$J('#yingwenzhaiyaoTxt').textbox('getValue').length,"
    "qt:$J('#othersTxt').textbox('getValue')});"
)

io.open(base + '/eval_tmp.json', 'w', encoding='utf-8').write(
    json.dumps({'js': js}, ensure_ascii=False)
)
print('written js len', len(js))
