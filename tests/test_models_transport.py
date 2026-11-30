import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from agent.paths import ROOT
from agent import models

SCHEMA={'type':'object','properties':{'review_scope':{'type':'object','properties':{'physical_pages':{'type':'array','uniqueItems':True,'items':{'type':'integer'}}}}}}

def nested_error():
    inner={'type':'error','status':400,'error':{'message':"Invalid schema: 'schema.properties.review_scope.properties.physical_pages.uniqueItems' is not permitted when strict is true. https://private.invalid/?key=sk-SECRET Authorization: Bearer SECRET",'type':'invalid_request_error','param':'text.format.schema','code':'invalid_json_schema'}}
    return json.dumps({'type':'error','message':json.dumps(inner)})+'\n'+json.dumps({'type':'turn.failed','error':{'message':json.dumps(inner)}})

class ModelTransportTests(unittest.TestCase):
    def test_nested_schema_error_overrides_stderr_refresh_timeout_without_persisting_body(self):
        d=models.cli_diagnostic(1,nested_error(),'ERROR skill load failed; models refresh request timed out',schema=SCHEMA)
        self.assertEqual(d['category'],'schema_rejected');self.assertEqual(d['exit_code'],1);self.assertEqual(d['http_statuses'],[400]);self.assertIn('invalid_json_schema',d['error_codes']);self.assertIn('text.format.schema',d['error_params']);self.assertEqual(d['schema_paths'],['schema.properties.review_scope.properties.physical_pages.uniqueItems']);self.assertIn('uniqueItems',d['schema_keywords'])
        for secret in ('SECRET','private.invalid','Authorization','Bearer','Invalid schema:'):self.assertNotIn(secret,json.dumps(d))
    def test_success_is_not_failed_by_stderr_or_nested_warning_errors(self):
        d=models.cli_diagnostic(0,nested_error()+'\n'+json.dumps({'type':'turn.completed','usage':{}}),'ERROR IMA skill missing frontmatter; models refresh timed out',schema=SCHEMA)
        self.assertEqual(d['category'],'success');self.assertEqual(d['error_codes'],[]);self.assertEqual(d['http_statuses'],[]);self.assertEqual(d['schema_paths'],[]);self.assertTrue(d['stderr_present'])

    def test_https_fallback_error_item_preserves_a_complete_restricted_turn(self):
        events = [
            {'type': 'error', 'message': 'Reconnecting... 5/5'},
            {'type': 'item.completed', 'item': {
                'type': 'error',
                'message': 'Falling back from WebSockets to HTTPS transport. Authorization: Bearer SECRET',
            }},
            {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': '{"ok":true}'}},
            {'type': 'turn.completed', 'usage': {'input_tokens': 10}},
        ]
        stream = '\n'.join(map(json.dumps, events))
        diagnostic = models.cli_diagnostic(0, stream, forbid_tools=True)
        self.assertEqual(diagnostic['category'], 'success')
        self.assertEqual(diagnostic['tool_call_count'], 0)
        self.assertTrue(diagnostic['tool_audit_complete'])
        self.assertFalse(diagnostic['tool_policy_violation'])
        self.assertNotIn('SECRET', json.dumps(diagnostic))

        for item_type, tool_count, audit_complete in (
            ('UNTRUSTED-SECRET', 0, False),
            ('command_execution', 1, True),
        ):
            with self.subTest(item_type=item_type):
                unexpected = {'type': 'item.completed', 'item': {'id': 'test', 'type': item_type}}
                stream = '\n'.join(map(json.dumps, [*events[:-1], unexpected, events[-1]]))
                diagnostic = models.cli_diagnostic(0, stream, forbid_tools=True)
                self.assertEqual(diagnostic['category'], 'tool_protocol_violation')
                self.assertEqual(diagnostic['tool_call_count'], tool_count)
                self.assertEqual(diagnostic['tool_audit_complete'], audit_complete)
                self.assertTrue(diagnostic['tool_policy_violation'])
                self.assertNotIn('SECRET', json.dumps(diagnostic))

    def test_failed_error_items_use_only_allowlisted_provider_details(self):
        for event_type, error, statuses, codes, category in (
            ('item.completed', {'code': 'insufficient_quota', 'status': 429}, [429],
             ['insufficient_quota'], 'rate_or_quota_rejected'),
            ('item.updated', {'code': 'rate_limit_exceeded', 'status': '429'}, [429],
             ['rate_limit_exceeded'], 'rate_or_quota_rejected'),
            ('item.started', {'status_code': 429}, [429], [], 'provider_http_error'),
        ):
            with self.subTest(event_type=event_type, error=error):
                event = {'type': event_type, 'item': {
                    'type': 'error', 'error': {**error, 'message': 'Bearer SECRET'},
                }}
                diagnostic = models.cli_diagnostic(1, json.dumps(event), forbid_tools=True)
                self.assertEqual(diagnostic['category'], category)
                self.assertEqual(diagnostic['http_statuses'], statuses)
                self.assertEqual(diagnostic['error_codes'], codes)
                self.assertFalse(diagnostic['tool_policy_violation'])
                self.assertNotIn('SECRET', json.dumps(diagnostic))

    def test_unknown_failure_does_not_invent_authentication_or_budget_cause(self):
        d=models.cli_diagnostic(1,'','ERROR refresh timed out; URL https://secret.invalid/path?token=SECRET',schema=SCHEMA)
        self.assertEqual(d['category'],'cli_execution_failed');self.assertEqual(d['error_codes'],[]);self.assertNotIn('SECRET',json.dumps(d))
        known=models.cli_diagnostic(1,json.dumps({'type':'error','error':{'code':'invalid_api_key','status_code':401}}))
        self.assertEqual(known['category'],'authentication_rejected');self.assertEqual(known['http_statuses'],[401])
    def test_structured_cli_error_records_allowlisted_details_and_never_retries(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            root=Path(td);(root/'tmp').mkdir()
            with patch('subprocess.run',return_value=SimpleNamespace(returncode=1,stdout=nested_error(),stderr='SECRET warning')) as call:
                with self.assertRaises(models.ModelOutputError) as caught:models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root)
            self.assertEqual(call.call_count,1);e=caught.exception;self.assertEqual(e.diagnostic['category'],'schema_rejected');self.assertIn('invalid_json_schema',str(e));self.assertIn('uniqueItems',str(e));self.assertNotIn('SECRET',str(e))
            receipt=json.loads((root/e.diagnostic_path).read_text());self.assertEqual(receipt['exit_code'],1);self.assertEqual(receipt['requested_model'],models.REVIEWER_MODEL);self.assertNotIn('SECRET',json.dumps(receipt));self.assertNotIn('private.invalid',json.dumps(receipt))
    def test_timeout_records_no_captured_body_or_credentials(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            root=Path(td);(root/'tmp').mkdir()
            with patch('subprocess.run',side_effect=subprocess.TimeoutExpired('codex',300,output='SECRET',stderr='Bearer SECRET')):
                with self.assertRaises(models.ModelOutputError) as caught:models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root)
            self.assertEqual(caught.exception.diagnostic['category'],'timeout');self.assertIn('Synthesis timed out',str(caught.exception));self.assertNotIn('SECRET',str(caught.exception))
    def test_success_and_invalid_output_have_distinct_receipts(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            root=Path(td);(root/'tmp').mkdir()
            def successful(cmd,**kwargs):
                Path(cmd[cmd.index('-o')+1]).write_text('{"ok":true}')
                return SimpleNamespace(returncode=0,stdout=json.dumps({'type':'turn.completed','usage':{'input_tokens':2}}),stderr='ERROR skill warning')
            with patch('subprocess.run',side_effect=successful):payload,meta=models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root)
            self.assertTrue(payload['ok']);self.assertEqual(meta['transport_diagnostic']['category'],'success');self.assertIsNone(meta['returned_model'])
            def invalid(cmd,**kwargs):
                Path(cmd[cmd.index('-o')+1]).write_text('SECRET invalid body')
                return SimpleNamespace(returncode=0,stdout=json.dumps({'type':'turn.completed'}),stderr='')
            with patch('subprocess.run',side_effect=invalid):
                with self.assertRaises(models.ModelOutputError) as caught:models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root)
            self.assertEqual(caught.exception.diagnostic['category'],'invalid_json_output');self.assertNotIn('SECRET',str(caught.exception))

    def test_restricted_call_rejects_actual_tools_even_with_success_exit(self):
        tool={'id':'PRIVATE-ID','type':'command_execution','command':'cat /private/SECRET','aggregated_output':'SECRET'}
        stream='\n'.join(json.dumps(v) for v in [{'type':'item.started','item':tool},{'type':'item.completed','item':tool},{'type':'turn.completed'}])
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            root=Path(td);(root/'tmp').mkdir()
            def transport(cmd,**kwargs):
                Path(cmd[cmd.index('-o')+1]).write_text('{"ok":true}')
                return SimpleNamespace(returncode=0,stdout=stream,stderr='ERROR unrelated warning')
            with patch('subprocess.run',side_effect=transport):
                with self.assertRaises(models.ModelOutputError) as caught:models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root,forbid_tools=True)
            d=caught.exception.diagnostic;self.assertEqual(d['category'],'tool_protocol_violation');self.assertEqual(d['tool_call_count'],1);self.assertEqual(d['tool_event_count'],2);self.assertEqual(d['tool_type_counts'],{'command_execution':1});self.assertTrue(d['turn_completed']);self.assertNotIn('SECRET',json.dumps(d));self.assertNotIn('PRIVATE-ID',json.dumps(d))
            with patch('subprocess.run',side_effect=transport):payload,meta=models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root)
            self.assertTrue(payload['ok']);self.assertEqual(meta['transport_diagnostic']['tool_call_count'],1);self.assertEqual(meta['transport_diagnostic']['tool_policy'],'allow')
    def test_plain_reasoning_and_text_are_not_tools_and_unknown_items_fail_closed(self):
        stream='\n'.join(json.dumps(v) for v in [{'type':'item.completed','item':{'id':'a','type':'reasoning','text':'Think'}},{'type':'item.completed','item':{'id':'b','type':'agent_message','text':'PDF mentions command_execution as text, not a tool call'}},{'type':'turn.completed'}])
        d=models.cli_diagnostic(0,stream,forbid_tools=True);self.assertEqual(d['category'],'success');self.assertEqual(d['tool_call_count'],0);self.assertTrue(d['tool_audit_complete'])
        unknown=models.cli_diagnostic(0,json.dumps({'type':'item.completed','item':{'type':'UNTRUSTED-SECRET'}})+'\n'+json.dumps({'type':'turn.completed'}),forbid_tools=True)
        self.assertEqual(unknown['category'],'tool_protocol_violation');self.assertFalse(unknown['tool_audit_complete']);self.assertNotIn('UNTRUSTED-SECRET',json.dumps(unknown))
    def test_reasoning_effort_is_task_override_only_and_validated_before_call(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            root=Path(td);(root/'tmp').mkdir();commands=[]
            def transport(cmd,**kwargs):
                commands.append(cmd);Path(cmd[cmd.index('-o')+1]).write_text('{"ok":true}')
                return SimpleNamespace(returncode=0,stdout=json.dumps({'type':'turn.completed'}),stderr='')
            with patch('subprocess.run',side_effect=transport) as call:
                _,default=models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root)
                _,override=models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root,reasoning_effort='high')
                with self.assertRaises(ValueError):models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root,reasoning_effort='unbounded')
            for command in commands:
                self.assertEqual(command[:4], ['codex', 'exec', '--disable', 'responses_websockets_v2'])
                self.assertIn('model_providers.openai.supports_websockets=false', command)
            self.assertEqual(call.call_count,2);self.assertFalse(any('model_reasoning_effort' in a for a in commands[0]));self.assertIn('model_reasoning_effort="high"',commands[1]);self.assertIsNone(default['requested_effort']);self.assertEqual(override['requested_effort'],'high');self.assertEqual(override['effort_source'],'task_override')
            receipt=json.loads((root/override['transport_diagnostic_path']).read_text());self.assertEqual(receipt['requested_effort'],'high')

    def test_codex_disable_websockets_covers_configured_providers_without_secret_leak(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            root=Path(td);(root/'tmp').mkdir();codex_home=root/'codex_home';codex_home.mkdir()
            (codex_home/'config.toml').write_text(
                'model_provider = "cliproxy"\n'
                '[model_providers.cliproxy]\n'
                'name = "cliproxy"\n'
                'base_url = "https://secret-proxy.invalid/v1"\n'
                'experimental_bearer_token = "sk-TOP-SECRET"\n'
                '[model_providers.OpenAI]\n'
                'name = "OpenAI"\n'
                '[model_providers."unsafe.key;rm"]\n'
                'name = "bad"\n'
            )
            commands=[]
            def transport(cmd,**kwargs):
                commands.append(cmd);Path(cmd[cmd.index('-o')+1]).write_text('{"ok":true}')
                return SimpleNamespace(returncode=0,stdout=json.dumps({'type':'turn.completed'}),stderr='')
            with patch.dict('os.environ',{'CODEX_HOME':str(codex_home)}), patch('subprocess.run',side_effect=transport):
                _,meta=models.structured_cli('prompt',SCHEMA,models.REVIEWER_MODEL,root=root)
            cmd=commands[0]
            self.assertEqual(cmd[:4], ['codex', 'exec', '--disable', 'responses_websockets_v2'])
            for expected in (
                'model_providers.OpenAI.supports_websockets=false',
                'model_providers.cliproxy.supports_websockets=false',
                'model_providers.openai.supports_websockets=false',
            ):
                self.assertIn(expected, cmd)
            self.assertFalse(any('unsafe.key' in a for a in cmd))
            receipt=json.loads((root/meta['transport_diagnostic_path']).read_text())
            blob=json.dumps({'cmd':cmd,'meta':meta,'receipt':receipt})
            for secret in ('sk-TOP-SECRET','secret-proxy.invalid','experimental_bearer_token'):
                self.assertNotIn(secret, blob)
            # Malformed or missing config.toml falls back cleanly to built-in openai.
            (codex_home/'config.toml').write_text('not = [valid toml')
            self.assertEqual(
                models._codex_disable_websocket_args({'CODEX_HOME':str(codex_home)}),
                ['--disable', 'responses_websockets_v2', '-c', 'model_providers.openai.supports_websockets=false'],
            )

    def test_codex_home_pool_round_robin_and_deterministic_thread_failover_without_path_or_secret_leak(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            root=Path(td);(root/'tmp').mkdir()
            ch1=root/'ch1_cliproxy';ch2=root/'ch2_dedicated'
            ch1.mkdir();ch2.mkdir()
            (ch1/'config.toml').write_text('[model_providers.cliproxy]\nname = "cliproxy"\nexperimental_bearer_token = "sk-CH1-SECRET"\n')
            (ch2/'config.toml').write_text('[model_providers.OpenAI]\nname = "OpenAI"\nexperimental_bearer_token = "sk-CH2-SECRET"\n')
            seen_homes=[];seen_cmds=[]
            call_idx=0
            def transport(cmd,**kwargs):
                nonlocal call_idx
                call_idx+=1
                h=kwargs['env'].get('CODEX_HOME')
                seen_homes.append(h);seen_cmds.append(cmd)
                if call_idx==3:
                    # Simulate transient HTTP 429 on whichever channel was selected on call 3,
                    # AND advance global sequence by 1 in between to prove thread-local failover still switches channels!
                    next(models._CODEX_POOL_SEQ)
                    err={'type':'error','error':{'code':'rate_limit_exceeded','status':429,'message':'Bearer sk-CH-SECRET'}}
                    return SimpleNamespace(returncode=1,stdout=json.dumps(err),stderr='')
                Path(cmd[cmd.index('-o')+1]).write_text('{"ok":true}')
                return SimpleNamespace(returncode=0,stdout=json.dumps({'type':'turn.completed','usage':{'input_tokens':5}}),stderr='')

            models._CODEX_TLS.last_failed_home=None
            pool_val=f'{ch1}:{ch2}'
            with patch.dict('os.environ',{'CODEX_HOME_POOL':pool_val},clear=False), patch('subprocess.run',side_effect=transport):
                models.structured_cli('p1',SCHEMA,models.REVIEWER_MODEL,root=root)
                models.structured_cli('p2',SCHEMA,models.REVIEWER_MODEL,root=root)
                with self.assertRaises(models.ModelOutputError) as fail3:
                    models.structured_cli('p3',SCHEMA,models.REVIEWER_MODEL,root=root)
                _,meta4=models.structured_cli('p3',SCHEMA,models.REVIEWER_MODEL,root=root)

            # Calls 1 & 2 alternate across ch1 and ch2:
            self.assertEqual(set(seen_homes[:2]), {str(ch1), str(ch2)})
            # Call 3 failed with 429 -> Call 4 deterministically fails over to the OTHER channel despite _CODEX_POOL_SEQ shift!
            self.assertNotEqual(seen_homes[2], seen_homes[3])
            self.assertIsNone(models._CODEX_TLS.last_failed_home)
            # Per-channel provider websocket disable flags match each chosen CODEX_HOME:
            for h, cmd in zip(seen_homes, seen_cmds):
                if h == str(ch1):
                    self.assertIn('model_providers.cliproxy.supports_websockets=false', cmd)
                else:
                    self.assertIn('model_providers.OpenAI.supports_websockets=false', cmd)
            # Zero secrets or CODEX_HOME paths leak into receipts, meta, or exceptions:
            r3=json.loads((root/fail3.exception.diagnostic_path).read_text())
            r4=json.loads((root/meta4['transport_diagnostic_path']).read_text())
            blob=json.dumps({'e3':str(fail3.exception),'r3':r3,'meta4':meta4,'r4':r4})
            for forbidden in ('sk-CH1-SECRET','sk-CH2-SECRET','sk-CH-SECRET',str(ch1),str(ch2)):
                self.assertNotIn(forbidden, blob)
            # Invalid non-existent CODEX_HOME_POOL fails loudly rather than silently dropping to ~/.codex:
            with patch.dict('os.environ',{'CODEX_HOME_POOL':str(root/'missing_dir')}):
                with self.assertRaises(ValueError):
                    models.structured_cli('p',SCHEMA,models.REVIEWER_MODEL,root=root)

if __name__=='__main__':unittest.main()
