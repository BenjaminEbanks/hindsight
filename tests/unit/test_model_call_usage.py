"""Every model call keeps its time and tokens, so council time can be explained."""
from hindsight.budget import BudgetManager
from hindsight.config import HindsightConfig
from hindsight.models import make_model_fn, recorded
from hindsight.store import Store


class Chat:
    def __init__(self):
        self.payloads = []

    def inference_chat(self, model, messages, **payload):
        self.payloads.append(payload)
        return {"choices": [{"message": {"content": "RANKING: A"}}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 90,
                          "completion_tokens_details": {"reasoning_tokens": 0}}}


def test_recorded_call_keeps_tokens_and_params(tmp_path):
    cfg = HindsightConfig(project_dir=tmp_path, hindsight_home=tmp_path / "hs")
    store = Store(cfg.db_path)
    chat = Chat()
    fn = make_model_fn(chat, "judge-model", BudgetManager(store, cfg),
                       params=cfg.models.judge_params)
    assert recorded(store, "judge-model", "council_critique", fn)("rank these") == "RANKING: A"
    assert chat.payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}
    row = store.model_call(1)
    assert (row["input_tokens"], row["output_tokens"], row["reasoning_tokens"]) == (1200, 90, 0)
    assert row["seconds"] >= 0
