"""Write a tiny random-weight GGUF. It only has to load: the old server needs a
loaded model before it will render a prompt, and the renderer comes from the
model's config, not from its weights.

    uv run --no-project --with gguf --with numpy python tools/tiny_gguf.py out.gguf
"""
import sys
import numpy as np
import gguf

E, FF, V = 32, 64, 259
w = gguf.GGUFWriter(sys.argv[1], "llama")
w.add_context_length(131072); w.add_embedding_length(E); w.add_block_count(1)
w.add_feed_forward_length(FF); w.add_head_count(2); w.add_head_count_kv(2)
w.add_layer_norm_rms_eps(1e-5); w.add_rope_dimension_count(E // 2); w.add_file_type(0)
w.add_tokenizer_model("llama")
w.add_token_list(["<unk>", "<s>", "</s>"] + [f"<0x{i:02X}>" for i in range(256)])
w.add_token_scores([0.0] * V)
w.add_token_types([2, 3, 3] + [6] * 256)
w.add_bos_token_id(1); w.add_eos_token_id(2); w.add_unk_token_id(0)
r = np.random.default_rng(0)
def t(name, *shape): w.add_tensor(name, r.standard_normal(shape, dtype=np.float32) * 0.02)
t("token_embd.weight", V, E); t("output.weight", V, E)
w.add_tensor("output_norm.weight", np.ones(E, dtype=np.float32))
for n in ("attn_norm", "ffn_norm"): w.add_tensor(f"blk.0.{n}.weight", np.ones(E, dtype=np.float32))
for n in ("attn_q", "attn_k", "attn_v", "attn_output"): t(f"blk.0.{n}.weight", E, E)
t("blk.0.ffn_gate.weight", FF, E); t("blk.0.ffn_up.weight", FF, E); t("blk.0.ffn_down.weight", E, FF)
w.write_header_to_file(); w.write_kv_data_to_file(); w.write_tensors_to_file(); w.close()
