export const localAgents = `import os
os.environ["HF_HUB_OFFLINE"] = "1"

import torch
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from opentelemetry import trace
from transformers import AutoModel, AutoModelForCausalLM, AutoTokenizer

torch.set_num_threads(4)
tracer = trace.get_tracer("catalog")
documents = ["A blue bicycle costs 13", "A red bicycle costs 42", "A green hat costs 7"]
question = "How much does a red bicycle cost?"

@torch.inference_mode()
def rank(model_id, candidates, operation):
    with tracer.start_as_current_span(operation, attributes={
        "gen_ai.operation.name": operation, "gen_ai.request.model": model_id
    }, record_exception=False) as span:
        tokenizer = AutoTokenizer.from_pretrained(model_id, local_files_only=True)
        encoder = AutoModel.from_pretrained(model_id, local_files_only=True).eval()
        batch = tokenizer([question, *candidates], padding=True, return_tensors="pt")
        states = encoder(**batch).last_hidden_state
        mask = batch.attention_mask.unsqueeze(-1)
        vectors = states[:, 0] if operation == "rerank" else (states * mask).sum(1) / mask.sum(1)
        scores = torch.cosine_similarity(vectors[0], vectors[1:])
        span.set_attribute("app.candidate_count", len(candidates))
        return [candidates[index] for index in scores.argsort(descending=True).tolist()]

model_id = "TinyLlama/TinyLlama-1.1B-Chat-v1.0"
tokenizer = AutoTokenizer.from_pretrained(model_id, local_files_only=True)
model = AutoModelForCausalLM.from_pretrained(model_id, local_files_only=True).eval()

class LocalModel(BaseChatModel):
    model_name: str = model_id

    @property
    def _llm_type(self):
        return "tinyllama"

    @torch.inference_mode()
    def _generate(self, messages, **kwargs):
        prompt = messages[-1].content
        batch = tokenizer(prompt, return_tensors="pt")
        size = batch.input_ids.shape[1]
        stops = [tokenizer.eos_token_id, tokenizer.encode("\\n", add_special_tokens=False)[-1]]
        result = model.generate(**batch, max_new_tokens=16, do_sample=False,
                                eos_token_id=stops, pad_token_id=tokenizer.eos_token_id)[0, size:]
        text = tokenizer.decode(result, skip_special_tokens=True).strip()
        usage = dict(input_tokens=size, output_tokens=len(result), total_tokens=size + len(result))
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text, usage_metadata=usage))])

def ask(name, prompt):
    agent = create_agent(LocalModel(), name=name)
    state = agent.invoke({"messages": [("user", prompt)]})
    return state["messages"][-1].content

with tracer.start_as_current_span("catalog", attributes={"gen_ai.operation.name": "invoke_workflow"}):
    with tracer.start_as_current_span("search", attributes={"gen_ai.operation.name": "retrieval"}):
        hits = rank("sentence-transformers/all-MiniLM-L6-v2", documents, "embeddings")[:2]
    best = rank("BAAI/bge-small-en-v1.5", hits, "rerank")[0]
    price = ask("extractor", f"A pen costs 53: 53\\nA book costs 81: 81\\n{best}:")
    answer = ask("reporter", f"Input: 53\\nOutput: 53\\nInput: 81\\nOutput: 81\\nInput: {price}\\nOutput:")
    assert price == answer == "42", (price, answer)
    print(answer)`
