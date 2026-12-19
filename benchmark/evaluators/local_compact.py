"""Optional all-GPU, row-wise INT8 weight storage. Evaluate as a separate configuration."""
import os
from pathlib import Path
from .judge_providers import LocalJudge


class CompactJudge(LocalJudge):
    def __init__(self):
        os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1')
        import torch
        import transformers
        from transformers import AutoTokenizer,AutoModelForCausalLM

        class Linear(torch.nn.Module):
            def __init__(self,layer):
                super().__init__()
                w=layer.weight.detach().to('cuda',dtype=torch.float32)
                scale=w.abs().amax(dim=1,keepdim=True).clamp_min_(1.e-8).div_(127)
                self.register_buffer('scale',scale.bfloat16())
                self.register_buffer('values',w.div_(scale).round_().clamp_(-127,127).to(torch.int8))
                self.bias=layer.bias
                self.in_features=layer.in_features
                self.out_features=layer.out_features

            def forward(self,x):
                return torch.nn.functional.linear(x,self.values.bfloat16()*self.scale,self.bias)

        path=Path.home()/'.cache/huggingface/hub/models--Qwen--Qwen3-4B/snapshots/1cfa9a7208912126459214e8b04321603b3df60c'
        self.judge_id='local-q8'
        self.family='Qwen'
        self.tok=AutoTokenizer.from_pretrained(path,local_files_only=True,trust_remote_code=False)
        self.model=AutoModelForCausalLM.from_pretrained(path,local_files_only=True,trust_remote_code=False,
                         use_safetensors=True,device_map='cpu',dtype=torch.bfloat16)
        for layer in self.model.model.layers:
            for block in [layer.mlp,layer.self_attn]:
                for name,module in list(block.named_children()):
                    if isinstance(module,torch.nn.Linear):
                        setattr(block,name,Linear(module))
        self.model.to('cuda').eval()
        self.info=dict(judge_id=self.judge_id,family=self.family,model=path.parents[1].name,revision=path.name,
             device_map='cuda',transformers=transformers.__version__,torch=torch.__version__,
             do_sample=False,enable_thinking=False,dtype='symmetric per-output INT8 linear weights; BF16 compute',tools=False)
        print('Loaded INT8',path.name,flush=True)


if __name__=='__main__':
    from .llm_judge import dev_run
    dev_run(CompactJudge(),'dev_q8')
