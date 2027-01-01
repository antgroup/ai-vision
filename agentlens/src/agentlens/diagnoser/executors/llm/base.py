"""Shared one-shot LLM metric execution."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from agentlens.diagnoser.base import (
    ApplicabilitySkipped,
    Executor,
    ExecutorFailure,
    parse_user_metrics,
)
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.errors import TaskCancelledError
from agentlens.domain.llm_options import llm_runtime_options
from agentlens.domain.metric_definition import MetricDefinition, metric_definitions
from agentlens.infra.llm_judge import JudgeUnavailable, LLMJudge
from agentlens.infra.llm_judge.attempts import (
    AttemptAuditError,
    AttemptHooks,
    AttemptObservation,
    AttemptRefused,
)
from agentlens.service.datasource.projection import Projection
from agentlens.service.datasource.projection.expressions import (
    FanOutResult,
    iter_template_expressions,
    preprocess,
    query,
    replace_template_expressions,
    serialize,
)
from agentlens.service.datasource.trace import Trace
from agentlens.service.datasource.variables import (
    ImageVariableError,
    is_unsupported_trace_subpath,
    resolve_image_vars,
    resolve_prompt_vars,
)


@dataclass(frozen=True)
class PreparedLlmInput:
    rendered_prompt: str
    image_urls: list[str] = field(default_factory=list, repr=False)
    execution_evidence: dict[str, Any] = field(default_factory=dict)
    system_prompt: str | None = field(default=None, repr=False)
    logprobs: bool | None = None


def _render_prompt(prompt: str, inputs: dict[str, Any]) -> str:
    def _replace(expression: str) -> str:
        value = inputs.get(expression, "")
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, default=str)
        return str(value) if value is not None else ""

    return replace_template_expressions(prompt, _replace)


def append_metric_keys(prompt: str, definitions: list[MetricDefinition]) -> str:
    """Add the exact metric keys required by the shared Judge contract."""
    names = ", ".join(definition.name for definition in definitions)
    return f"{prompt}\n\n<metric_keys>{names}</metric_keys>"


def _extract_var_names(prompt: str) -> set[str]:
    return {expression for _, _, expression in iter_template_expressions(prompt)}


def _resolve_llm_inputs(trace: Trace, var_names: set[str]) -> dict[str, Any]:
    """Resolve the registered semantic or raw CUSTOM inputs without a history window."""
    return resolve_prompt_vars(trace, var_names)


def _has_attribution_input(value: Any) -> bool:
    # An explicit empty list (e.g. no tool actions) can itself be evidence.
    if isinstance(value, FanOutResult):
        return any(_has_attribution_input(item) for item in value)
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None


def _resolve_attribution_inputs(trace: Trace, variables: set[str]) -> dict[str, Any]:
    # The normal Span renderer loses the distinction between no matches and a literal [].
    span_paths = {name for name in variables if name.startswith(("spans[", "spans."))}
    inputs = _resolve_llm_inputs(trace, variables - span_paths)
    if span_paths:
        data = preprocess({"spans": trace.spans})
        inputs.update({path: query(path, data) for path in span_paths})
    for name in variables:
        if is_unsupported_trace_subpath(name):
            raise ValueError("Attribution requires a supported Trace path")
        if not _has_attribution_input(inputs.get(name)):
            raise ValueError("Attribution requires unavailable Trace inputs")
    for path in span_paths:
        value = inputs[path]
        rendered = "[]" if value == [] else serialize(value)
        # A list of strings can become blank when joined for the prompt.
        if not rendered.strip():
            raise ValueError("Attribution requires non-blank Span inputs")
        inputs[path] = rendered
    return inputs


def _valid_attribution_text(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    # JSON decoding can leave an unpaired surrogate that would break Trial serialization.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _build_judge(spec: dict[str, Any]) -> LLMJudge:
    model = spec.get("model") or {}
    base_url = model.get("endpoint")
    api_key = str(model.get("api_key") or "")
    model_id = model.get("model_id")
    if not (base_url and model_id):
        raise JudgeUnavailable("模型连接未配置或不可用")
    enable_thinking = spec.get("enable_thinking", False)
    if enable_thinking is not None and not isinstance(enable_thinking, bool):
        raise JudgeUnavailable("LLM spec.enable_thinking 必须是布尔值或 null")
    temperature = spec.get("temperature", 0)
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
        raise JudgeUnavailable("LLM spec.temperature 必须是数值")
    if not 0 <= temperature <= 2:
        raise JudgeUnavailable("LLM spec.temperature 必须在 0 到 2 之间")
    try:
        runtime_options = llm_runtime_options(spec)
    except ValueError as exc:
        raise JudgeUnavailable(f"LLM spec.{exc}") from exc
    if "request_timeout_sec" in runtime_options:
        runtime_options["timeout"] = runtime_options.pop("request_timeout_sec")
    return LLMJudge(
        base_url,
        api_key,
        model_id,
        enable_thinking=enable_thinking,
        temperature=float(temperature),
        **runtime_options,
    )


def prepare_llm_input(
    trace: Trace,
    spec: dict[str, Any],
    definitions: list[MetricDefinition],
    *,
    extra_inputs: dict[str, Any] | None = None,
) -> PreparedLlmInput:
    """Resolve one shared text-and-image input for Trial and formal execution."""
    prompt = str(spec.get("prompt") or "")
    system = spec.get("system_prompt") or ""
    system_vars = _extract_var_names(system)
    if any(is_unsupported_trace_subpath(var) for var in system_vars):
        raise ExecutorFailure("invalid_spec", "Unsupported Trace subpath in system_prompt")
    inputs = _resolve_llm_inputs(trace, _extract_var_names(prompt) | system_vars)
    if extra_inputs:
        inputs.update(extra_inputs)
    rendered = append_metric_keys(_render_prompt(prompt, inputs), definitions)
    image_var_names = [str(name) for name in spec.get("image_vars", [])]
    try:
        image_urls = resolve_image_vars(trace, image_var_names)
    except ImageVariableError as exc:
        raise ExecutorFailure(
            "invalid_image_input",
            "LLM 图片输入无效",
            {"error": str(exc)},
        ) from exc

    image_hosts: list[str] = []
    for image_url in image_urls:
        host = (urlsplit(image_url).hostname or "").lower()
        if host and host not in image_hosts:
            image_hosts.append(host)
    execution_evidence = {
        "agent_run": {
            "rendered_prompt": rendered,
            "multimodal": bool(image_urls),
            "image_count": len(image_urls),
            "image_hosts": image_hosts,
        }
    }
    return PreparedLlmInput(
        rendered_prompt=rendered,
        system_prompt=_render_prompt(system, inputs) if system.strip() else None,
        logprobs=spec.get("logprobs"),
        image_urls=image_urls,
        execution_evidence=execution_evidence,
    )


def judge_prepared_input(
    judge: LLMJudge,
    prepared: PreparedLlmInput,
    *,
    attempts: AttemptHooks | None = None,
    cancel_check: Callable[[], bool] | None = None,
    cancel_sleep: Callable[[float], None] | None = None,
    on_observation: Callable[[AttemptObservation], None] | None = None,
) -> dict[str, Any]:
    """Call Judge without changing the legacy pure-text method shape."""
    kwargs: dict[str, Any] = {}
    if prepared.system_prompt:
        kwargs["system_prompt"] = prepared.system_prompt
    if prepared.logprobs is not None:
        kwargs["logprobs"] = prepared.logprobs
    if prepared.image_urls:
        kwargs["image_urls"] = prepared.image_urls
    if attempts is not None:
        kwargs["attempts"] = attempts
    if cancel_check is not None:
        kwargs["cancel_check"] = cancel_check
    if cancel_sleep is not None:
        kwargs["cancel_sleep"] = cancel_sleep
    if on_observation is not None:
        kwargs["on_observation"] = on_observation
    return judge.judge(prepared.rendered_prompt, **kwargs)


class LlmMetricExecutor(Executor):
    """One Judge call parsed into the shared Metric protocol."""

    def __init__(self, spec: dict[str, Any], *, judge: LLMJudge | None = None) -> None:
        super().__init__(spec)
        self._judge: LLMJudge | None = judge
        self.attempt_hooks_for: Callable[[str], AttemptHooks] | None = None
        self.cancel_check: Callable[[], bool] | None = None
        self.cancel_sleep: Callable[[float], None] | None = None
        self.on_judge_observation: Callable[[AttemptObservation], None] | None = None

    def _judge_client(self) -> LLMJudge:
        if self._judge is None:
            self._judge = _build_judge(self.spec)
        return self._judge

    def close(self) -> None:
        if self._judge is not None:
            self._judge.close()
            self._judge = None

    def _projection_for_evaluation(self, trace: Trace) -> Projection | None:
        return trace.require_projection()

    def _extra_prompt_inputs(
        self,
        trace: Trace,
        projection: Projection | None,
    ) -> dict[str, Any]:
        return {}

    def evaluate(self, trace: Trace) -> DiagnosisResult:
        if self.cancel_check is not None and self.cancel_check():
            raise TaskCancelledError("task canceled before llm evaluate")
        projection = self._projection_for_evaluation(trace)
        definitions = metric_definitions(self.spec)
        names = [definition.name for definition in definitions]
        prompt = str(self.spec.get("prompt") or "")
        if not prompt or not names:
            raise ExecutorFailure("invalid_spec", "LLM 诊断器缺少 prompt 或 metrics")

        prepared = prepare_llm_input(
            trace,
            self.spec,
            definitions,
            extra_inputs=self._extra_prompt_inputs(trace, projection),
        )

        execution_evidence = prepared.execution_evidence
        try:
            hooks = self.attempt_hooks_for(trace.trace_id) if self.attempt_hooks_for else None
            output = judge_prepared_input(
                self._judge_client(),
                prepared,
                attempts=hooks,
                cancel_check=self.cancel_check,
                cancel_sleep=self.cancel_sleep,
                on_observation=self.on_judge_observation,
            )
            if "judge_requests" in output:
                execution_evidence["judge_requests"] = output["judge_requests"]
            metrics = self._parse_judge_output(output, definitions)
            if "label_probability" in output:
                execution_evidence["label_probability"] = output["label_probability"]
            if self.spec.get("classification_enabled") is True:
                self._classify(trace, metrics, hooks, execution_evidence)
        except AttemptRefused as exc:
            if exc.historical_attempts == 0:
                raise ApplicabilitySkipped("budget_exhausted: no request reservation") from exc
            raise ExecutorFailure(
                "judge_budget_exhausted",
                "request budget exhausted after historical attempt",
                execution_evidence,
            ) from exc
        except AttemptAuditError as exc:
            raise ExecutorFailure(
                "request_accounting_failed", "request accounting unavailable", execution_evidence
            ) from exc
        except JudgeUnavailable as exc:
            execution_evidence["judge_requests"] = getattr(exc, "observations", [])
            raise ExecutorFailure(
                "judge_unavailable",
                "LLM 评判失败",
                {**execution_evidence, "error": str(exc)},
            ) from exc
        except ExecutorFailure as exc:
            raise ExecutorFailure(exc.code, exc.msg, execution_evidence) from exc
        return DiagnosisResult(
            metrics=metrics,
            execution=Execution.succeeded(execution_evidence),
        )

    def _classify(
        self, trace: Trace, metrics: list[Metric], hooks: AttemptHooks | None, evidence: dict
    ) -> None:
        bad = [item for item in metrics if item.verdict.value == "bad"]
        if not bad:
            return
        if self.cancel_check is not None and self.cancel_check():
            raise TaskCancelledError("task canceled before attribution")
        entries = []
        code = "invalid_response"
        try:
            system = self.spec.get("classification_system_prompt") or ""
            user = self.spec["classification_user_prompt"]
            variables = _extract_var_names(system) | _extract_var_names(user)
            try:
                inputs = _resolve_attribution_inputs(trace, variables)
            except RecursionError as exc:
                raise ValueError("Attribution input exceeds the nesting limit") from exc
            findings = [
                {"name": item.name, "reason": item.reason, "evidence": item.evidence}
                for item in bad
            ]
            prompt = (
                _render_prompt(user, inputs)
                + "\n"
                + json.dumps(findings, ensure_ascii=False)
                + '\nReturn {"classifications":[{"name":"...","classification":"...","'
                'classification_reason":"..."}]} with one entry per finding.'
            )
            classify_kwargs: dict[str, Any] = {
                "system_prompt": _render_prompt(system, inputs),
                "attribution": True,
                "attempts": hooks,
            }
            if self.cancel_check is not None:
                classify_kwargs["cancel_check"] = self.cancel_check
            if self.cancel_sleep is not None:
                classify_kwargs["cancel_sleep"] = self.cancel_sleep
            if self.on_judge_observation is not None:
                classify_kwargs["on_observation"] = self.on_judge_observation
            output = self._judge_client().judge(prompt, **classify_kwargs)
            entries = output["classifications"]
            if "judge_requests" in output:
                evidence.setdefault("judge_requests", []).extend(output["judge_requests"])
        except AttemptRefused:
            code = "budget_exhausted"
        except JudgeUnavailable as exc:
            observations = getattr(exc, "observations", [])
            evidence.setdefault("judge_requests", []).extend(observations)
            if not observations or observations[-1].get("failure_kind") != "unparseable_response":
                code = "judge_unavailable"
        except (ValueError, TypeError, KeyError, ExecutorFailure):
            code = "invalid_input"
        outcomes = {}
        for item in bad:
            matches = [
                row for row in entries if isinstance(row, dict) and row.get("name") == item.name
            ]
            row = matches[0] if len(matches) == 1 else {}
            valid = all(
                _valid_attribution_text(row.get(key))
                for key in ("classification", "classification_reason")
            )
            outcomes[item.name] = {
                "status": "succeeded" if valid else code,
                "classification": row["classification"].strip() if valid else "unknown",
                "classification_reason": row["classification_reason"].strip() if valid else None,
            }
        evidence["classification"] = {"metrics": outcomes}

    def _parse_judge_output(
        self,
        output: dict[str, Any],
        definitions: list[MetricDefinition],
    ) -> list[Metric]:
        return parse_user_metrics(output, [definition.name for definition in definitions])

    def applicability_skip_reason(self, trace: Trace) -> str | None:
        projection = self._projection_for_evaluation(trace)
        # Prepare and validate the complete input before deciding to skip. Invalid
        # input/image/spec remains FAILED rather than being concealed by missing vars.
        definitions = metric_definitions(self.spec)
        if not self.spec.get("prompt") or not definitions:
            raise ExecutorFailure("invalid_spec", "LLM 诊断器缺少 prompt 或 metrics")
        prepare_llm_input(
            trace, self.spec, definitions, extra_inputs=self._extra_prompt_inputs(trace, projection)
        )
        required = self.spec.get("required_vars", [])
        if not isinstance(required, list) or any(
            not isinstance(name, str) or not name.strip() for name in required
        ):
            raise ExecutorFailure("invalid_spec", "required_vars 必须是非空变量名数组")
        values = _resolve_llm_inputs(trace, set(required))
        missing = [name for name in required if values.get(name) in (None, "", [], {})]
        return f"missing_required_evidence: {', '.join(missing)}" if missing else None
