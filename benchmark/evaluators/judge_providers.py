"""Stateless local judge providers. No tools, retrieval, credential or conversation history."""
import os
import json
import urllib.request
import urllib.error
from abc import ABC,abstractmethod
from pathlib import Path


class Incomplete(ValueError):
    pass


class JudgeProvider(ABC):
    @abstractmethod
    def complete(self,system,user,context,limit):
        """Return raw response, usage metadata."""
        raise NotImplementedError


class ProviderError(RuntimeError):
    """A safe failure category: never expose HTTP bodies or authentication headers."""


class OpenAICompatibleJudge(JudgeProvider):
    """One stateless HTTP request per call; no tools, history, retrieval or SDK retries.

    `revision` is the operator's requested snapshot identifier. Returned model IDs
    and fingerprints are logged separately; an alias is never an immutable revision.
    UTF-8 bytes conservatively bound input tokens before making a paid request.
    """
    def __init__(self, config):
        self.judge_id=config['judge_id']
        self.family=config['family']
        self.model=config['model']
        self.base_url=config['base_url'].rstrip('/')
        if not self.base_url.startswith('https://'):
            raise ValueError('HTTPS judge endpoint required')
        self.key_env=config['api_key_env']
        if not os.environ.get(self.key_env):
            raise ProviderError('credential_unavailable')
        self.timeout=config.get('timeout_seconds',55)
        self.parameters=config.get('parameters',{'temperature':0})
        allowed={'temperature','top_p','seed','enable_thinking','thinking','reasoning_effort'}
        if set(self.parameters)-allowed:
            raise ValueError('unsupported inference setting')
        self.info=dict(judge_id=self.judge_id,family=self.family,
            model=self.model,requested_revision=config.get('revision'),
            revision_status='requested_identifier_only; server revision may be unavailable',
            base_url=self.base_url,parameters=self.parameters,tools=False,
            session='fresh two-message request; no conversation id',
            context_accounting='conservative UTF-8 byte upper bound plus 256 template tokens')

    def complete(self,system,user,context,limit):
        upper=len(system.encode('utf8'))+len(user.encode('utf8'))+256
        if upper+limit>context:
            raise Incomplete('full input exceeds conservative context budget')
        payload=dict(model=self.model,messages=[{'role':'system','content':system},
                     {'role':'user','content':user}],max_tokens=limit,stream=False,**self.parameters)
        request=urllib.request.Request(self.base_url+'/chat/completions',
            data=json.dumps(payload,ensure_ascii=False,allow_nan=False).encode('utf8'),
            headers={'Authorization':'Bearer '+os.environ[self.key_env],
                     'Content-Type':'application/json'},method='POST')
        try:
            with urllib.request.urlopen(request,timeout=self.timeout) as response:
                obj=json.load(response)
        except urllib.error.HTTPError as exc:
            raise ProviderError('http_'+str(exc.code)) from None
        except (urllib.error.URLError,TimeoutError,OSError):
            raise ProviderError('connection_or_timeout') from None
        choice=obj['choices'][0]
        raw=choice['message'].get('content')
        if not isinstance(raw,str):
            raise ProviderError('missing_text_response')
        if choice.get('finish_reason') not in ('stop','length'):
            raise ProviderError('incomplete_or_filtered_response')
        usage=obj.get('usage',{})
        return raw,dict(input_tokens=usage.get('prompt_tokens'),
            output_tokens=usage.get('completion_tokens'),total_tokens=usage.get('total_tokens'),
            details=usage,finish_reason=choice.get('finish_reason'),
            limit_reached=choice.get('finish_reason')=='length',actual_cost_usd=None,
            returned_model=obj.get('model'),system_fingerprint=obj.get('system_fingerprint'),
            response_id=obj.get('id'),reported_revision=obj.get('model_version'),
            input_token_upper_bound=upper)


def configured(path):
    """JSON is valid YAML. Secrets stay in environment variables, never in config."""
    configs=json.loads(Path(path).read_bytes())['judges']
    if len({x['judge_id'] for x in configs})!=len(configs):
        raise ValueError('duplicate judge_id')
    return [OpenAICompatibleJudge(x) for x in configs if x.get('enabled',True)]


class LocalJudge(JudgeProvider):
    def __init__(self,path,family,judge_id,device_budget='5550MiB'):
        os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1')
        import torch,transformers
        from transformers import AutoTokenizer,AutoModelForCausalLM
        path=Path(path)
        self.judge_id=judge_id
        self.family=family
        self.tok=AutoTokenizer.from_pretrained(path,local_files_only=True,trust_remote_code=False)
        self.model=AutoModelForCausalLM.from_pretrained(path,local_files_only=True,trust_remote_code=False,
             use_safetensors=True,device_map='auto',dtype=torch.bfloat16,
             max_memory={0:device_budget,'cpu':'16GiB'} if torch.cuda.is_available() else {'cpu':'16GiB'})
        self.model.eval()
        self.info=dict(judge_id=judge_id,family=family,model=path.parents[1].name,revision=path.name,
             device_map=self.model.hf_device_map,transformers=transformers.__version__,torch=torch.__version__,
             do_sample=False,enable_thinking=False,dtype='bfloat16',tools=False)
        print('Loaded',path.name,flush=True)

    def complete(self,system,user,context,limit):
        import torch
        messages=[{'role':'system','content':system},{'role':'user','content':user}]
        inputs=self.tok.apply_chat_template(messages,add_generation_prompt=True,enable_thinking=False,
                                           return_tensors='pt',return_dict=True).to(self.model.device)
        n=inputs['input_ids'].shape[1]
        if n+limit>min(context,self.model.config.max_position_embeddings):
            raise Incomplete('full input exceeds common context')
        with torch.inference_mode():
            ids=self.model.generate(**inputs,max_new_tokens=limit,do_sample=False,
                     use_cache=True,pad_token_id=self.tok.eos_token_id)[0,n:]
        return self.tok.decode(ids,skip_special_tokens=True),dict(input_tokens=n,output_tokens=len(ids),
                        limit_reached=len(ids)==limit,actual_cost_usd=None)


def local():
    p=Path.home()/'.cache/huggingface/hub/models--Qwen--Qwen3-4B/snapshots/1cfa9a7208912126459214e8b04321603b3df60c'
    return LocalJudge(p,'Qwen','local-1')
