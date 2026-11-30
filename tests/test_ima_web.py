"""IMA management boundary tests; controller mocked, no external login or sync."""
import base64
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request,urlopen
from unittest.mock import patch
from agent.silicon_web import Handler
from agent.ima_web_bridge import public_response

class IMAManagementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);cls.server.daemon_threads=True
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start();cls.base='http://127.0.0.1:'+str(cls.server.server_port)
    @classmethod
    def tearDownClass(cls):cls.server.shutdown();cls.server.server_close();cls.thread.join()
    def request(self,path,*,method='GET',body=None,headers=None):
        request=Request(self.base+path,data=body,method=method,headers=headers or {})
        try:response=urlopen(request,timeout=5)
        except HTTPError as error:response=error
        with response:return response.status,dict(response.headers),response.read()
    def session(self):
        status,headers,body=self.request('/api/ima/session');self.assertEqual(status,200)
        return {'Origin':self.base,'Cookie':headers['Set-Cookie'].split(';',1)[0],'X-IMA-CSRF':json.loads(body)['csrf'],'Content-Type':'application/json'}
    def test_session_and_page_are_not_cacheable(self):
        for path in ('/ima','/api/ima/session'):
            status,headers,body=self.request(path);self.assertEqual(status,200);self.assertEqual(headers['Cache-Control'],'no-store');self.assertEqual(headers['X-Frame-Options'],'DENY');self.assertIn("frame-ancestors 'none'",headers['Content-Security-Policy'])
        self.assertIn('HttpOnly',self.request('/api/ima/session')[1]['Set-Cookie']);self.assertIn('SameSite=Strict',self.request('/api/ima/session')[1]['Set-Cookie'])
    def test_only_fixed_same_origin_csrf_post_reaches_controller(self):
        headers=self.session();safe={'ok':True,'status':{'process_running':True,'auth_state':'auth_required'}}
        with patch('agent.ima_web_bridge.controller',return_value=safe) as controller:
            self.assertEqual(self.request('/api/ima/check',method='POST',body=b'{}',headers=headers)[0],200);controller.assert_called_once_with('check')
        for changed in ({'Origin':'http://evil.invalid'},{'X-IMA-CSRF':'wrong'},{'Cookie':''},{'Origin':''},{'Sec-Fetch-Site':'cross-site'}):
            with patch('agent.ima_web_bridge.controller') as controller:
                self.assertEqual(self.request('/api/ima/sync',method='POST',body=b'{}',headers={**headers,**changed})[0],403);controller.assert_not_called()
    def test_fields_methods_size_and_origin_are_restricted(self):
        headers=self.session()
        for body in (b'{"path":"/etc/passwd"}',b'[]',b'{"action":"eval"}',b'bad'):
            with patch('agent.ima_web_bridge.controller') as controller:
                self.assertEqual(self.request('/api/ima/check',method='POST',body=body,headers=headers)[0],400);controller.assert_not_called()
        self.assertEqual(self.request('/api/ima/check',method='POST',body=b' '*1025,headers=headers)[0],413)
        self.assertEqual(self.request('/api/ima/check',method='POST',body=b'{}',headers={**headers,'Content-Type':'text/plain'})[0],415)
        self.assertEqual(self.request('/api/ima/sync',method='GET')[0],404)
        self.assertEqual(self.request('/api/ima/sync',method='PUT',body=b'{}',headers=headers)[0],405)
        self.assertEqual(self.request('/api/records',method='POST',body=b'{}',headers=headers)[0],405)
        self.assertEqual(self.request('/api/ima/session',headers={'Origin':'http://evil.invalid'})[0],403)
        self.assertEqual(self.request('/api/ima/session',headers={'Host':'evil.invalid:'+str(self.server.server_port)})[0],403)
    def test_unauthenticated_sync_and_controller_failure_are_explicit(self):
        headers=self.session()
        with patch('agent.ima_web_bridge.controller',return_value={'ok':False,'error_code':'AUTH_REQUIRED','message':'请先扫码登录。','status':{'auth_state':'auth_required'}}):
            status,_,body=self.request('/api/ima/sync',method='POST',body=b'{}',headers=headers);self.assertEqual(status,403);self.assertEqual(json.loads(body)['error_code'],'AUTH_REQUIRED')
        with patch('agent.ima_web_bridge.controller',side_effect=OSError('private internal detail')):
            status,_,body=self.request('/api/ima/check',method='POST',body=b'{}',headers=headers);self.assertEqual(status,503);self.assertNotIn(b'private',body)
    def test_poll_uses_cached_status_only(self):
        with patch('agent.ima_web_bridge.controller',return_value={'ok':True,'status':{'auth_state':'not_checked'}}) as controller:
            self.assertEqual(self.request('/api/ima/status')[0],200);controller.assert_called_once_with('sync_status')
        with patch('agent.ima_web_bridge.controller',return_value={'ok':True,'status':{'qr_available':False}}) as controller:
            self.assertEqual(self.request('/api/ima/qr')[0],409);controller.assert_called_once_with('sync_status')
        with patch('agent.ima_web_bridge.controller',return_value={'ok':True,'status':{'qr_available':True}}) as controller:
            self.assertEqual(self.request('/api/ima/qr')[0],200)
            self.assertEqual(controller.call_args_list[-1].args,('qr',));self.assertEqual(controller.call_args_list[-1].kwargs,{'refresh':False})
    def test_resume_is_capability_gated_and_uses_no_user_job_arguments(self):
        headers=self.session()
        with patch('agent.ima_web_bridge.controller',return_value={'ok':True,'status':{'capabilities':{}}}) as controller:
            self.assertEqual(self.request('/api/ima/resume',method='POST',body=b'{}',headers=headers)[0],409);controller.assert_called_once_with('sync_status')
        with patch('agent.ima_web_bridge.controller',side_effect=[{'ok':True,'status':{'capabilities':{'resume_only':True}}},{'ok':True,'status':{'auth_state':'authenticated','job':{'state':'running','mode':'resume'}}}]) as controller:
            self.assertEqual(self.request('/api/ima/resume',method='POST',body=b'{}',headers=headers)[0],200)
            self.assertEqual([c.args for c in controller.call_args_list],[('sync_status',),('sync_resume',)])
        with patch('agent.ima_web_bridge.controller') as controller:
            self.assertEqual(self.request('/api/ima/resume',method='POST',body=b'{"job_id":"outside"}',headers=headers)[0],400);controller.assert_not_called()

    def test_controller_projection_never_exposes_raw_credentials_or_paths(self):
        raw={'ok':True,'cookie':'private','signed_url':'https://private.invalid','message':'https://private.invalid?signature=private','status':{'auth_state':'authenticated','session_instance':'private','headers':{'private':'private'},'job':{'id':'safe-id','state':'running','receipt_path':'/private/path','message':'safe','counts':{'total':2,'api_key':123}}}}
        value=public_response(raw);text=json.dumps(value);self.assertNotIn('private',text);self.assertNotIn('api_key',text);self.assertEqual(value['status']['job']['counts'],{'total':2})
        with self.assertRaises(ValueError):public_response({'ok':True,'qr_base64':base64.b64encode(b'not a png').decode()})
