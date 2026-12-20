"""Local OpenAI-compatible serving for an existing Docs08 PEFT adapter."""
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18091)
    parser.add_argument("--context-size", type=int, default=4096)
    args = parser.parse_args()
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required for this local NF4 server")
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    tokenizer = AutoTokenizer.from_pretrained(str(args.base), local_files_only=True)
    quantization = BitsAndBytesConfig(
        load_in_4bit=True, bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=dtype, bnb_4bit_use_double_quant=True,
    )
    print("Loading local Qwen3-4B and Docs08 adapter", flush=True)
    base = AutoModelForCausalLM.from_pretrained(
        str(args.base), local_files_only=True, dtype=dtype,
        device_map={"": 0}, quantization_config=quantization,
    )
    model = PeftModel.from_pretrained(base, str(args.adapter), is_trainable=False, local_files_only=True)
    model.eval()
    lock = threading.Lock()

    def template(messages):
        return tokenizer.apply_chat_template(messages, tokenize=False,
                                             add_generation_prompt=True, enable_thinking=False)

    class Handler(BaseHTTPRequestHandler):
        def send_json(self, status, value):
            data = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == "/v1/models":
                self.send_json(200, {"object": "list", "data": [{"id": "docs08", "object": "model"}]})
            elif self.path == "/health":
                self.send_json(200, {"status": "ok", "model": "docs08"})
            elif self.path == "/props":
                self.send_json(200, {"default_generation_settings": {"n_ctx": args.context_size},
                                     "supports_streaming": False})
            else:
                self.send_json(404, {"error": "not found"})

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 256000:
                    raise ValueError("invalid request size")
                payload = json.loads(self.rfile.read(size))
                if self.path == "/apply-template":
                    self.send_json(200, {"prompt": template(payload["messages"])})
                    return
                if self.path == "/tokenize":
                    self.send_json(200, {"tokens": tokenizer.encode(payload["content"], add_special_tokens=False)})
                    return
                if self.path != "/v1/chat/completions" or payload.get("model") != "docs08":
                    self.send_json(404, {"error": "model or endpoint not found"})
                    return
                if payload.get("stream"):
                    self.send_json(400, {"error": "use stream=false for the local Docs08 server"})
                    return
                cap = int(payload.get("max_tokens", 256))
                with lock, torch.inference_mode():
                    inputs = tokenizer(template(payload["messages"]), return_tensors="pt").to("cuda")
                    count = inputs["input_ids"].shape[1]
                    if cap < 1 or count + cap > args.context_size:
                        raise ValueError("context limit exceeded")
                    temperature = float(payload.get("temperature", 0))
                    output = model.generate(
                        **inputs, do_sample=temperature > 0, temperature=temperature or None,
                        top_p=None, top_k=None, max_new_tokens=cap, use_cache=True,
                        repetition_penalty=float(payload.get("repetition_penalty", 1.05)),
                        pad_token_id=tokenizer.eos_token_id,
                    )[0, count:]
                    tokens = int(output.shape[0])
                    ends = model.generation_config.eos_token_id
                    ends = ends if isinstance(ends, list) else [ends]
                    finish = "length" if tokens >= cap and int(output[-1]) not in ends else "stop"
                    text = tokenizer.decode(output, skip_special_tokens=True).strip()
                self.send_json(200, {
                    "id": "chatcmpl-" + uuid4().hex, "object": "chat.completion",
                    "created": int(time.time()), "model": "docs08",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                 "finish_reason": finish}],
                    "usage": {"prompt_tokens": count, "completion_tokens": tokens, "total_tokens": count + tokens},
                })
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            except (ValueError, KeyError, TypeError):
                self.send_json(400, {"error": "invalid request or context limit"})
            except Exception as exc:
                print("Inference error:", type(exc).__name__, flush=True)
                self.send_json(500, {"error": "inference failed"})

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Docs08 ready on http://127.0.0.1:{args.port}/v1", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
