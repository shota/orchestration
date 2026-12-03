#!/usr/bin/env python3
"""Serve the local qinbox UI on loopback only."""
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import subprocess
import sys
from urllib.parse import urlsplit

from qinbox import Inbox, InboxError

PAGE = r'''<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>qinbox · PdM への回答</title><style>
:root{color-scheme:light dark;--bg:#f4f5f8;--card:#fff;--text:#182132;--muted:#596477;--line:#c7ceda;--accent:#245aca;--selected:#e9f0ff;--danger:#b02727}
@media(prefers-color-scheme:dark){:root{--bg:#141820;--card:#202734;--text:#eef1f7;--muted:#b3bece;--line:#515e73;--accent:#99baff;--selected:#263e60;--danger:#ffabab}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.6 system-ui,sans-serif;overflow-wrap:anywhere}main{max-width:760px;margin:auto;padding:16px}h1{font-size:1.5rem;margin:0}h2{font-size:1.12rem;margin:.4em 0}p{white-space:pre-wrap;margin:.5em 0}.hint,.meta,small{color:var(--muted);font-size:.85rem}.tabs{display:flex;overflow-x:auto;gap:8px;padding:12px 0;position:sticky;top:0;background:var(--bg);z-index:2}.tabs button{white-space:nowrap;flex-shrink:0}.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin:12px 0}.answered{opacity:.7}.answered:focus-within{opacity:1}button{font:inherit;color:inherit;background:var(--card);border:1px solid var(--line);border-radius:9px;padding:10px 12px;cursor:pointer;touch-action:manipulation}button[aria-pressed=true]{border:2px solid var(--accent);background:var(--selected)}button:focus-visible,textarea:focus-visible,summary:focus-visible{outline:3px solid var(--accent);outline-offset:2px}button:disabled{opacity:.45;cursor:default}.option{display:block;text-align:left;width:100%;margin:8px 0}.option strong,.option small{display:block}.option strong{font-size:1rem}.option small{margin-top:4px;white-space:pre-wrap}.recommended{color:var(--accent);font-size:.8rem}fieldset{border:0;padding:0;margin:20px 0}legend{font-weight:700;white-space:pre-wrap}textarea{width:100%;max-width:100%;font:inherit;padding:9px;border:1px solid var(--line);border-radius:8px;color:var(--text);background:var(--bg);min-height:85px}summary{cursor:pointer}details{margin:12px 0}a{color:var(--accent)}ul{padding-left:22px}.submit{width:100%;font-weight:700;background:var(--selected);border-color:var(--accent)}.preview{border-radius:8px;background:var(--bg);padding:10px;margin:10px 0;white-space:pre-wrap}.error{color:var(--danger)}.feedback{white-space:pre-wrap}code{font-size:.85em}#empty{color:var(--muted)}[hidden]{display:none!important}
figure{margin:12px 0}figure img{display:block;width:100%;height:auto;border-radius:9px;border:1px solid var(--line);background:var(--bg)}figcaption{white-space:pre-wrap;color:var(--muted)}
</style></head><body><main><h1>質問への回答</h1><div class="hint">PdM からの確認事項 · 30秒ごとに更新</div><nav id="tabs" class="tabs" aria-label="プロジェクト"></nav><p id="global" role="status"></p><div id="cards"></div><p id="empty" hidden>このタブに質問はありません。</p></main>
<script>
'use strict';
const TOKEN=__TOKEN__, nodes=new Map(), drafts=new Map();
let selected=new URLSearchParams(location.search).get('p')||'', loading=false;
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
const options=x=>[...x.options,{key:'X',label:'その他（自由に書く）'}];
const summary=(q,choices,other={})=>q.id+' '+q.questions.map(x=>x.key+(choices[x.key]||'未選択')+(choices[x.key]==='X'?'「'+(other[x.key]||'')+'」':'')).join(' ');
function answerStatus(q){return q.answer.notified?'回答済み・PdM に届けた':'回答済み・PdM に届けられなかった。PdM のペインで知らせて';}
function appendImages(parent,q,images){
 for(const image of images||[]){
  const figure=el('figure'), link=el('a'), img=el('img'), caption=el('figcaption',image.caption);
  link.href='/api/image/'+encodeURIComponent(q.id)+'/'+encodeURIComponent(image.file);link.target='_blank';link.rel='noopener noreferrer';
  img.loading='lazy';img.alt=image.caption;
  img.addEventListener('error',()=>{link.replaceWith(el('p','画像を読み込めませんでした（'+image.file+'）','error'));},{once:true});
  img.src=link.href;link.append(img);figure.append(link,caption);parent.append(figure);
 }
}
function makeCard(q){
 const card=el('article',undefined,'card'+(q.answer?' answered':''));card.dataset.project=q.project;
 card.append(el('div',q.id+' · '+q.ticket+' · '+q.kind,'meta'),el('h2',q.title));appendImages(card,q,q.images);
 const context=el('details');context.append(el('summary','概略と今の状況'),el('h3','チケットの概略'),el('p',q.overview),el('h3','今の状況'),el('p',q.status_text));card.append(context);
 const checklist=items=>{if(items&&items.length){const ul=el('ul');for(const item of items)ul.append(el('li',item));return ul;}return el('span');};
 card.append(checklist(q.check_items));
 if(q.answer){
  card.append(el('p',answerStatus(q)),el('p',summary(q,q.answer.choices,q.answer.other),'preview'),el('p',q.answer.note));
  if(q.answer.notify_error)card.append(el('p',q.answer.notify_error,'error'));
  const more=el('details');more.append(el('summary','質問と選択肢を確認'));
  for(const x of q.questions){const field=el('fieldset');field.append(el('legend',x.key+'. '+x.text));appendImages(field,q,x.images);field.append(checklist(x.check_items));for(const o of options(x))field.append(el('p',o.key+' · '+o.label+'\n'+(o.effect||'')+'\n'+(o.risk||'')));more.append(field);}card.append(more);
 }else{
  const draft={choices:{},other:{},note:'',dirty:false,busy:false};drafts.set(q.id,draft);
  const form=el('form'), preview=el('div',summary(q,draft.choices),'preview');preview.setAttribute('aria-live','polite');
  const send=el('button','送信','submit');send.type='submit';send.disabled=true;
  const complete=()=>q.questions.every(x=>draft.choices[x.key]&&(draft.choices[x.key]!=='X'||(draft.other[x.key]||'').trim()));
  const update=()=>{preview.textContent=summary(q,draft.choices,draft.other);send.disabled=draft.busy||!complete();};
  const feedback=el('p',undefined,'feedback');feedback.setAttribute('role','status');
  for(const x of q.questions){
   const field=el('fieldset');field.append(el('legend',x.key+'. '+x.text));appendImages(field,q,x.images);field.append(checklist(x.check_items));
   const buttons=[],otherLabel=el('label','その他の内容（必須）'),otherInput=el('textarea');
   otherLabel.hidden=true;otherInput.setAttribute('aria-label',x.key+'. その他の内容（必須）');otherLabel.append(otherInput);
   otherInput.addEventListener('input',()=>{draft.other[x.key]=otherInput.value;draft.dirty=true;update();});
   for(const o of options(x)){
    const b=el('button',undefined,'option');b.type='button';b.setAttribute('aria-pressed','false');b.append(el('strong',o.key+' · '+o.label));
    if(x.recommended===o.key)b.append(el('span','★ 推奨','recommended'));
    if(o.effect)b.append(el('small','何が起きるか: '+o.effect));if(o.risk)b.append(el('small','リスク・コスト: '+o.risk));
    b.addEventListener('click',()=>{if(draft.busy)return;draft.choices[x.key]=o.key;draft.dirty=true;for(const [key,btn] of buttons)btn.setAttribute('aria-pressed',String(key===o.key));otherLabel.hidden=o.key!=='X';otherInput.required=o.key==='X';update();});
    buttons.push([o.key,b]);field.append(b);
   }
   field.append(otherLabel);
   if(x.reason)field.append(el('p','推奨の理由: '+x.reason,'hint'));form.append(field);
  }
  const label=el('label','補足（任意）'),note=el('textarea');note.setAttribute('aria-label','補足（任意）');note.placeholder='条件や、不合格の理由など';note.addEventListener('input',()=>{draft.note=note.value;draft.dirty=true;});label.append(note);form.append(label,preview,send,feedback);
  form.addEventListener('submit',async event=>{
   event.preventDefault();if(draft.busy||!complete())return;
   draft.busy=true;send.disabled=true;note.disabled=true;feedback.textContent='回答を保存して PdM に届けています…';
   for(const field of form.querySelectorAll('fieldset'))field.disabled=true;
   try{
    const response=await fetch('/api/answer',{method:'POST',headers:{'Content-Type':'application/json','X-Qinbox-Token':TOKEN},body:JSON.stringify({id:q.id,choices:draft.choices,other:draft.other,note:draft.note})});
    const result=await response.json();if(!response.ok)throw new Error(result.error||'送信できませんでした');
    drafts.delete(q.id);const replacement=makeCard(result);card.replaceWith(replacement);nodes.set(q.id,{node:replacement,q:result});await refresh();
   }catch(error){feedback.textContent=error.message+'。入力は残しています。二重送信せず、更新して回答状況を確認してください。';feedback.classList.add('error');}
   finally{draft.busy=false;update();note.disabled=false;for(const field of form.querySelectorAll('fieldset'))field.disabled=false;}
  });card.append(form);
 }
 const links=el('details');links.append(el('summary','詳細リンク・資料'));
 for(const value of q.details||[]){const p=el('p');try{const url=new URL(value);if(['http:','https:'].includes(url.protocol)){const a=el('a',value);a.href=url.href;a.target='_blank';a.rel='noopener noreferrer';p.append(a);}else p.append(el('code',value));}catch(_){p.append(el('code',value));}links.append(p);}card.append(links);
 return card;
}
function filter(){let visible=0;for(const {node} of nodes.values()){node.hidden=!!selected&&node.dataset.project!==selected;if(!node.hidden)visible++;}document.querySelector('#empty').hidden=visible!==0;}
function tabs(data,projects){
 const names=[...new Set([...projects,...data.map(q=>q.project)])].sort(), nav=document.querySelector('#tabs');nav.replaceChildren();
 for(const name of ['',...names]){const count=data.filter(q=>!q.answer&&(!name||q.project===name)).length;const b=el('button',(name||'すべて')+' ('+count+')');b.type='button';b.setAttribute('aria-pressed',String(selected===name));b.onclick=()=>{selected=name;const url=new URL(location.href);if(name)url.searchParams.set('p',name);else url.searchParams.delete('p');history.replaceState(null,'',url);tabs(data,projects);filter();};nav.append(b);}
}
async function refresh(){
 if(loading)return;loading=true;
 try{
  const response=await fetch('/api/questions',{cache:'no-store'});if(!response.ok)throw new Error('質問の取得に失敗しました');
  const data=await response.json(), container=document.querySelector('#cards'), seen=new Set();
  // Keep existing nodes (including focus, text and selected options) while editing.
  for(const q of data){seen.add(q.id);const old=nodes.get(q.id), draft=drafts.get(q.id);if(old&&draft&&(draft.dirty||draft.busy))continue;
   if(old&&JSON.stringify(old.q)===JSON.stringify(q))continue;
   const node=makeCard(q);if(old)old.node.replaceWith(node);else container.append(node);nodes.set(q.id,{node,q});}
  for(const [id,value] of nodes){const d=drafts.get(id);if(!seen.has(id)&&!(d&&(d.dirty||d.busy))){value.node.remove();nodes.delete(id);drafts.delete(id);}}
  // Move answered cards below unanswered ones; do not move active forms.
  for(const {node,q} of nodes.values())if(q.answer&&node!==container.lastElementChild)container.append(node);
  tabs(data,JSON.parse(response.headers.get('X-Qinbox-Projects')||'[]'));filter();document.querySelector('#global').textContent='';
 }catch(error){document.querySelector('#global').textContent=error.message+'。次の更新で再試行します。';}finally{loading=false;}
}
refresh();setInterval(refresh,30000);
</script></body></html>'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # No request headers or token-bearing page content is logged.
        message = (fmt % args).replace(self.server.token, '[redacted]')
        message = message.replace('\n', '\\n').replace('\r', '\\r')
        sys.stderr.write('qinbox ' + message + '\n')

    def valid_host(self):
        hosts = self.headers.get_all('Host', [])
        if len(hosts) != 1:
            return False
        match = re.fullmatch(r'([A-Za-z0-9.-]+)(?::([0-9]{1,5}))?', hosts[0])
        if not match:
            return False
        host, port = match.groups()
        if port is not None and not 1 <= int(port) <= 65535:
            return False
        host = host.lower()
        if port is not None and host in ('127.0.0.1', 'localhost'):
            return True
        allowed_hosts = os.environ.get('QINBOX_ALLOWED_HOSTS', '').split(',')
        return host in {allowed.strip().lower() for allowed in allowed_hosts}

    def respond(self, status, payload, content_type='application/json; charset=utf-8', extra=None):
        body = payload if isinstance(payload, bytes) else (payload.encode('utf-8') if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False).encode('utf-8'))
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'")
        if extra:
            for key, value in extra.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.valid_host():
            self.respond(403, {'error': 'Host が不正です'}); return
        path = urlsplit(self.path).path
        try:
            if path == '/health':
                self.respond(200, {'ok': True})
            elif path == '/':
                self.respond(200, PAGE.replace('__TOKEN__', json.dumps(self.server.token)), 'text/html; charset=utf-8')
            elif path.startswith('/api/image/'):
                parts = path.split('/')
                try:
                    if len(parts) != 5:
                        raise InboxError('画像 URL が不正です')
                    content, content_type = self.server.inbox.image(parts[3], parts[4])
                except (InboxError, OSError, ValueError):
                    self.respond(404, {'error': '画像が見つかりません'}); return
                self.respond(200, content, content_type)
            elif path == '/api/questions':
                projects = list(self.server.inbox.projects())
                # ASCII-only HTTP header, even for configured project names.
                self.respond(200, self.server.inbox.list(), extra={'X-Qinbox-Projects': json.dumps(projects)})
            else:
                self.respond(404, {'error': '見つかりません'})
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            self.log_message('GET failed: %s', str(exc))
            self.respond(500, {'error': '読み込みに失敗しました。サーバのログを確認してください'})

    def do_POST(self):
        if not self.valid_host():
            self.respond(403, {'error': 'Host が不正です'}); return
        if urlsplit(self.path).path != '/api/answer':
            self.respond(404, {'error': '見つかりません'}); return
        tokens = self.headers.get_all('X-Qinbox-Token', [])
        if len(tokens) != 1 or not hmac.compare_digest(tokens[0].encode(), self.server.token.encode()):
            self.respond(403, {'error': 'トークンが不正です。ページを開き直してください'}); return
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            self.respond(415, {'error': 'Content-Type: application/json が必要です'}); return
        try:
            lengths = self.headers.get_all('Content-Length', [])
            if self.headers.get('Transfer-Encoding') or len(lengths) != 1 or not re.fullmatch(r'[0-9]+', lengths[0]):
                raise InboxError('Content-Length が不正です')
            length = int(lengths[0])
            if not 0 < length <= 1048576:
                self.respond(413, {'error': '回答が大きすぎる、または空です'}); return
            body = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(body, dict) or not {'id', 'choices'} <= body.keys():
                raise InboxError('id と choices が必要です')
            if not isinstance(body['choices'], dict):
                raise InboxError('choices はオブジェクトで指定してください')
            result = self.server.inbox.answer(body['id'], body['choices'], body.get('note', ''), 'browser', other=body.get('other'))
            self.log_message('answer %s notified=%s', result['id'], result['answer']['notified'])
            self.respond(200, result)
        except InboxError as exc:
            self.respond(409 if str(exc) == '回答済みです' else 400, {'error': str(exc)})
        except (ValueError, UnicodeError) as exc:
            self.respond(400, {'error': 'JSON が不正です'})
        except OSError as exc:
            self.log_message('POST failed: %s', str(exc))
            self.respond(500, {'error': '保存に失敗しました。回答状況を更新して確認してください'})
        except subprocess.SubprocessError as exc:
            self.log_message('POST failed: %s', str(exc))
            self.respond(500, {'error': 'ホスト確認に失敗しました。回答状況を更新して確認してください'})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=8787, inbox=None):
        self.inbox = inbox or Inbox()
        self.token = secrets.token_hex(32)
        super().__init__(('127.0.0.1', port), Handler)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(15)
        return sock, address


if __name__ == '__main__':
    server = Server(int(os.environ.get('QINBOX_PORT', '8787')))
    sys.stderr.write(f'qinbox listening on http://127.0.0.1:{server.server_port}/\n')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
