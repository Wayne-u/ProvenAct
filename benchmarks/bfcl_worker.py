from __future__ import annotations

import argparse
import json
import os
import random
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace


def _install_model_config(source: Path, model: str) -> tuple[str, str]:
    sys.path.insert(0, str(source))
    module = types.ModuleType("bfcl_eval.constants.model_config")

    @dataclass
    class ModelConfig:
        model_name: str
        display_name: str
        url: str
        org: str
        license: str
        model_handler: object
        input_price: float | None = None
        output_price: float | None = None
        is_fc_model: bool = True
        underscore_to_dot: bool = False

    module.ModelConfig = ModelConfig
    module.MODEL_CONFIG_MAPPING = {}
    sys.modules[module.__name__] = module
    from bfcl_eval.model_handler.api_inference.openai_completion import (
        OpenAICompletionsHandler,
    )

    class LocalRAGOpenAIHandler(OpenAICompletionsHandler):
        def _build_client_kwargs(self):
            return {**super()._build_client_kwargs(), "max_retries": 5}

        def generate_with_backoff(self, **kwargs):
            kwargs.pop("store", None)
            return super().generate_with_backoff(**kwargs)

    fc_name = "localrag-bfcl-fc"
    prompt_name = "localrag-bfcl-prompt"
    common = {
        "model_name": model,
        "display_name": model,
        "url": "",
        "org": "LocalRAG configured provider",
        "license": "provider-defined",
        "model_handler": LocalRAGOpenAIHandler,
    }
    module.MODEL_CONFIG_MAPPING[fc_name] = ModelConfig(**common, is_fc_model=True)
    module.MODEL_CONFIG_MAPPING[prompt_name] = ModelConfig(
        **common, is_fc_model=False
    )
    return fc_name, prompt_name


def _selected_entries(categories: list[str], count: int, seed: int) -> dict[str, list]:
    from bfcl_eval.utils import load_dataset_entry

    selected: dict[str, list] = {}
    for category in categories:
        entries = sorted(load_dataset_entry(category), key=lambda item: item["id"])
        if count > len(entries):
            raise RuntimeError(
                f"{category} 只有 {len(entries)} 条，无法选择 {count} 条"
            )
        generator = random.Random(f"{seed}:{category}")
        selected[category] = sorted(
            generator.sample(entries, count), key=lambda item: item["id"]
        )
    return selected


def _generation_args(result_dir: Path) -> SimpleNamespace:
    return SimpleNamespace(
        temperature=0.001,
        include_input_log=True,
        exclude_state_log=False,
        num_threads=1,
        num_gpus=1,
        backend="vllm",
        gpu_memory_utilization=0.9,
        result_dir=result_dir,
        run_ids=True,
        allow_overwrite=True,
        skip_server_setup=True,
        local_model_path=None,
        lora_modules=None,
        enable_lora=False,
        max_lora_rank=None,
    )


def _read_json_lines(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def _build_summary(
    result_dir: Path,
    score_dir: Path,
    selection: dict[str, list],
) -> dict:
    from bfcl_eval.utils import find_file_by_category

    cases: list[dict] = []
    categories: dict[str, dict] = {}
    for category, entries in selection.items():
        model_dir = (
            result_dir / "localrag-bfcl-prompt"
            if category == "format_sensitivity"
            else result_dir / "localrag-bfcl-fc"
        )
        result_file = find_file_by_category(
            category, model_dir, is_result_file=True
        )
        score_model_dir = (
            score_dir / "localrag-bfcl-prompt"
            if category == "format_sensitivity"
            else score_dir / "localrag-bfcl-fc"
        )
        score_file = find_file_by_category(
            category, score_model_dir, is_score_file=True
        )
        results = {row["id"]: row for row in _read_json_lines(result_file)}
        scores = _read_json_lines(score_file)
        header = scores[0]
        failures = {row["id"]: row for row in scores[1:] if "id" in row}
        categories[category] = {
            "accuracy": header["accuracy"],
            "correct_count": header["correct_count"],
            "total_count": header["total_count"],
        }
        for entry in entries:
            case_id = entry["id"]
            cases.append(
                {
                    "status": "completed",
                    "benchmark": "bfcl_v4",
                    "case_id": case_id,
                    "category": category,
                    "score": 0 if case_id in failures else 1,
                    "failure": failures.get(case_id),
                    "usage": {
                        key: results[case_id].get(key)
                        for key in (
                            "latency",
                            "input_token_count",
                            "output_token_count",
                        )
                    },
                }
            )
    return {"categories": categories, "cases": cases}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--categories", required=True)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    api_key = os.environ.get("OPENAI_API_KEY")
    base_url = os.environ.get("OPENAI_BASE_URL")
    if not api_key or not base_url:
        raise RuntimeError("BFCL worker 缺少模型连接环境变量")

    source = args.source.resolve()
    output = args.output.resolve()
    result_dir = output / "official-results"
    score_dir = output / "official-scores"
    result_dir.mkdir(parents=True, exist_ok=True)
    score_dir.mkdir(parents=True, exist_ok=True)
    fc_name, prompt_name = _install_model_config(source, args.model)
    categories = [item for item in args.categories.split(",") if item]
    selection = _selected_entries(categories, args.count, args.seed)
    (output / "selection.json").write_text(
        json.dumps(
            {
                category: [entry["id"] for entry in entries]
                for category, entries in selection.items()
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    from bfcl_eval._llm_response_generation import generate_results
    from bfcl_eval.eval_checker.eval_runner import main as evaluate

    generation_args = _generation_args(result_dir)
    for category, entries in selection.items():
        registry = prompt_name if category == "format_sensitivity" else fc_name
        generate_results(generation_args, registry, entries)
    evaluate(
        [fc_name, prompt_name],
        categories,
        result_dir,
        score_dir,
        partial_eval=True,
    )
    summary = _build_summary(result_dir, score_dir, selection)
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
