import copy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'plugins'))
from omniduplex_native import inference_capacity as cap
from omniduplex_native import stage_capacity_contract as contract


@dataclass
class Context:
    stage_id: int
    stage_type: str
    stage_cfg: object
    vllm_config: object


def serialize(x):
    if isinstance(x, NS):
        return {k:serialize(v) for k,v in vars(x).items()}
    if isinstance(x, dict):
        return {k:serialize(v) for k,v in x.items()}
    if isinstance(x,list):
        return [serialize(v) for v in x]
    return x


def ctx_for(stage, value):
    typed=NS(stage_pipeline_config=NS(stage_id=stage,model_stage='asr'),
        model_config=NS(model='synthetic'),cache_config=NS(cache_dtype='auto'),
        connector_config=NS(),scheduler_config=NS(max_num_seqs=value,max_num_batched_tokens=512),
        parallel_config=NS(tensor_parallel_size=1,pipeline_parallel_size=1,data_parallel_size=1))
    return Context(stage,'llm',typed,NS(scheduler_config=NS(max_num_seqs=value)))


class ContractTests(unittest.TestCase):

    def test_parallel_capacity_reports_preserve_each_stage(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(contract,'REPORT',Path(tmp)/'head.json'), patch.object(contract,'_report',{'stages':{}}):
            start=threading.Barrier(3)
            def attach(service,value,nonce):
                start.wait(1)
                client=NS(_od_capacity_contract_committed=(service,value,7,nonce))
                contract.report_remote_capacity_attached(client)
            threads=[threading.Thread(target=attach,args=(name,value,nonce))
                     for name,value,nonce in (('asr',8,'a'*32),('llm',9,'b'*32))]
            for thread in threads:thread.start()
            start.wait(1)
            for thread in threads:thread.join(2);self.assertFalse(thread.is_alive())
            result=json.loads((Path(tmp)/'head.json').read_text())['stages']
            self.assertEqual({k:(v['value'],v['revision'],v['nonce']) for k,v in result.items()},
                             {'asr':(8,7,'a'*32),'llm':(9,7,'b'*32)})
            self.assertNotEqual(result['asr']['attachment'],result['llm']['attachment'])

    def test_head_worker_budget_inherited_before_engine_construction(self):
        with patch.dict(os.environ, {"OMNI_CAPACITY_PROJECT":"one","OMNI_CAPACITY_PROFILE":"cascade_shared","OMNI_CAPACITY_SERVICE":"head"}), patch.object(contract,"_remote_budget",None):
            contexts=[ctx_for(i,6) for i in range(5)]
            for c in contexts:
                c.stage_cfg.model_config.duplex_max_sessions=5
                c.stage_cfg.stage_id=c.stage_id
            plans=[NS(stage_id=c.stage_id,replicas=[NS(stage_cfg=c.stage_cfg)]) for c in contexts]
            master=NS(deployment_id="live-head")
            contract.install_head_worker_budget(master,plans)
            response=contract.deployment_query_response(master)
            contract.remember_head_worker_budget(response)
            record={"values":{"head":9,"asr":8},"revision":8}
            with patch.object(cap,"configured",return_value=record):
                for service,sid in cap.NATIVE["cascade_shared"].items():
                    os.environ["OMNI_CAPACITY_SERVICE"]=service
                    worker=copy.deepcopy(contexts[sid].stage_cfg)
                    worker.model_config.duplex_max_sessions=4  # YAML default, NOT current Head
                    worker.scheduler_config.max_num_seqs=8
                    contract.apply_head_worker_budget(worker,"live-head")
                    self.assertEqual(worker.model_config.duplex_max_sessions,5)
                    self.assertEqual(worker.scheduler_config.max_num_seqs,8)
                    self.assertEqual(serialize(worker.model_config),serialize(contexts[sid].stage_cfg.model_config))
                    self.assertEqual(contexts[sid].stage_cfg.model_config.duplex_max_sessions,5)
                with self.assertRaisesRegex(ValueError,"head_budget_unverified"):
                    contract.apply_head_worker_budget(worker,"changed-head")
                contract.remember_head_worker_budget({"deployment_id":"live-head"})
                with self.assertRaisesRegex(ValueError,"head_budget_unavailable"):
                    contract.apply_head_worker_budget(worker,"live-head")
                response[contract._HEAD_QUERY_FIELD]["project"]="other"
                contract.remember_head_worker_budget(response)
                with self.assertRaisesRegex(ValueError,"head_budget_identity_mismatch"):
                    contract.apply_head_worker_budget(worker,"live-head")
                response[contract._HEAD_QUERY_FIELD]["project"]="one"
                response[contract._HEAD_QUERY_FIELD]["stages"][str(sid)]=True
                contract.remember_head_worker_budget(response)
                with self.assertRaisesRegex(ValueError,"head_budget_invalid"):
                    contract.apply_head_worker_budget(worker,"live-head")


    def test_target_context_and_pool_sync_without_touching_other_stages(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(contract,'REPORT',Path(tmp)/'head.json'), patch.object(contract,'_report',None), patch.object(contract,'_manager',None), patch.dict(os.environ,{
                'OMNI_CAPACITY_PROJECT':'one','OMNI_CAPACITY_PROFILE':'cascade_shared','OMNI_CAPACITY_SERVICE':'head'}):
            manager=NS(_admission_count=lambda:0)
            contexts=[ctx_for(i,10) for i in range(5)]
            pools=[NS(stage_id=i,clients=[],stage_vllm_config=c.vllm_config) for i,c in enumerate(contexts)]
            contract.initialize_head_contract(manager,pools)
            base={'project':'one','profile':'cascade_shared','revision':5,'values':{'asr':8,'llm':12,'head':4}}
            with patch.object(cap,'configured',return_value=base):
                ctx=contexts[0]
                d=serialize(ctx.stage_cfg);d['scheduler_config']['max_num_seqs']=8
                d['_od_stage_capacity']={'project':'one','profile':'cascade_shared','service':'asr','revision':5,'nonce':'a'*32}
                for bad in (dict(d,_od_stage_capacity={**d['_od_stage_capacity'],'project':'other'}),
                            {k:v for k,v in d.items() if k!='_od_stage_capacity'}):
                    with self.assertRaises(ValueError):contract.prepare_remote_capacity(ctx,bad,1,serialize)
                changed=copy.deepcopy(d);changed['model_config']['model']='different'
                with self.assertRaisesRegex(ValueError,'config_mismatch'):contract.prepare_remote_capacity(ctx,changed,1,serialize)
                changed=copy.deepcopy(d);changed['scheduler_config']['max_num_batched_tokens']=256
                with self.assertRaisesRegex(ValueError,'config_mismatch'):contract.prepare_remote_capacity(ctx,changed,1,serialize)
                manager._admission_count=lambda:2
                with self.assertRaisesRegex(ValueError,'inflight_sessions'):contract.prepare_remote_capacity(ctx,d,1,serialize)
                manager._admission_count=lambda:0
                fresh, token=contract.prepare_remote_capacity(ctx,d,7,serialize)
                self.assertEqual(fresh.vllm_config.scheduler_config.max_num_seqs,8)
                self.assertEqual(ctx.vllm_config.scheduler_config.max_num_seqs,10)
                client=NS(_od_capacity_contract=token)
                pools[0].clients=[object()]
                with self.assertRaisesRegex(ValueError,'not_drained'):contract.commit_remote_capacity(pools[0],client)
                pools[0].clients=[]
                previous=contract.commit_remote_capacity(pools[0],client)
                contract.rollback_remote_capacity(client,previous)
                self.assertEqual(ctx.vllm_config.scheduler_config.max_num_seqs,10)
                self.assertEqual(pools[0].stage_vllm_config.scheduler_config.max_num_seqs,10)
                self.assertIsNone(client._od_capacity_contract_committed)
                contract.commit_remote_capacity(pools[0],client)
                pools[0].clients.append(client)
                contract.report_remote_capacity_attached(client)
                report=contract.loaded_head_contract()
                self.assertEqual((report['stages']['asr']['value'],report['stages']['asr']['revision'],report['stages']['asr']['nonce']),(8,5,'a'*32))
                self.assertEqual(ctx.stage_cfg.scheduler_config.max_num_seqs,8)
                self.assertEqual(pools[0].stage_vllm_config.scheduler_config.max_num_seqs,8)
                self.assertEqual(contexts[2].vllm_config.scheduler_config.max_num_seqs,10)
                # A second target can increase capacity independently, leaving ASR unchanged.
                ctx=contexts[2];d=serialize(ctx.stage_cfg);d['scheduler_config']['max_num_seqs']=12
                d['_od_stage_capacity']={'project':'one','profile':'cascade_shared','service':'llm','revision':5,'nonce':'b'*32}
                _,token=contract.prepare_remote_capacity(ctx,d,9,serialize)
                client=NS(_od_capacity_contract=token)
                contract.commit_remote_capacity(pools[2],client)
                pools[2].clients.append(client);contract.report_remote_capacity_attached(client)
                self.assertEqual(contract.loaded_head_contract()['stages']['llm']['value'],12)
                self.assertEqual(contexts[0].vllm_config.scheduler_config.max_num_seqs,8)

    def test_worker_consumes_only_its_target_and_head_keeps_own_startup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cap,'BOOT',Path(tmp)/'boot.json'),patch.dict(os.environ,{
                'OMNI_CAPACITY_PROJECT':'one','OMNI_CAPACITY_PROFILE':'cascade_shared'}):
            original={'pipeline':'omniduplex_cascade_judged','duplex_session':{'max_sessions':4},
                      'stages':[{'stage_id':i,'max_num_seqs':10,'model':'fixed-'+str(i)} for i in range(5)]}
            record={'version':1,'project':'one','profile':'cascade_shared','revision':7,
                    'values':{'head':5,'asr':8,'judge':12,'llm':6,'talker':9,'code2wav':11},'previous':{}}
            with patch.object(cap,'configured',return_value=record):
                for service,sid in cap.NATIVE['cascade_shared'].items():
                    source=copy.deepcopy(original)
                    self.assertTrue(cap.configure_native(source,['--stage-id',str(sid)]))
                    self.assertEqual(source['duplex_session']['max_sessions'],4)
                    self.assertEqual(source['stages'][sid]['max_num_seqs'],record['values'][service])
                    for i in range(5):
                        if i!=sid:self.assertEqual(source['stages'][i],original['stages'][i])
                    self.assertEqual(cap._boot_identity()['service'],service)
                source=copy.deepcopy(original)
                self.assertTrue(cap.configure_native(source,['--stage-id','none']))
                self.assertEqual(source['duplex_session']['max_sessions'],5)
                for service,sid in cap.NATIVE['cascade_shared'].items():
                    self.assertEqual(source['stages'][sid]['max_num_seqs'],record['values'][service])

    def test_actual_worker_boot_and_process_loaded_contract(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(cap,'BOOT',Path(tmp)/'boot.json'),patch.object(cap,'REPORT',Path(tmp)/'report.json'),patch.dict(os.environ,{
            'OMNI_CAPACITY_PROJECT':'one','OMNI_CAPACITY_PROFILE':'cascade_shared','OMNI_CAPACITY_SERVICE':'asr',
            'OMNI_CAPACITY_LOADED_REVISION':'5','OMNI_CAPACITY_STARTUP_VALUE':'8'}):
            cap._seed_boot('one','cascade_shared','asr',5)
            serialized=cap.add_registration_capacity({'scheduler_config':{'max_num_seqs':8}})
            cap.report_loaded(8,'stage')
            # Docker exec does not inherit the Python launch process's role env.
            del os.environ['OMNI_CAPACITY_SERVICE']
            loaded=cap.loaded(stage_contract=True)
            self.assertEqual(loaded['nonce'],serialized['_od_stage_capacity']['nonce'])
            self.assertEqual(loaded['value'],8)
            self.assertNotIn('nonce',cap.loaded())
            os.environ['OMNI_CAPACITY_SERVICE']='asr'
            cap._seed_boot('one','cascade_shared','asr',5)
            with self.assertRaisesRegex(ValueError,'boot_unverified'):cap.loaded(stage_contract=True)


if __name__=='__main__':unittest.main()
