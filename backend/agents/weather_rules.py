"""Local checks for the facts in a weather description."""

import re

from backend.agents.base import AgentState, BaseAgent
from backend.data.weather import Weather


class WeatherRuleCritic(BaseAgent):
    def __init__(self, weather: Weather):
        super().__init__("Critic")
        self.weather = weather

    async def process(self, state: AgentState) -> AgentState:
        answer = str(state["answer"]).casefold().replace("−", "-")
        weather = self.weather
        temperatures = {
            float(value.replace(",", "."))
            for value in re.findall(r"([+-]?\d+(?:[.,]\d+)?)\s*°\s*[cс]", answer)
        }
        issues = []
        if weather.condition not in answer:
            issues.append(f"Укажите условие прогноза: {weather.condition}.")
        if temperatures != {weather.temperature_2m}:
            issues.append(f"Проверьте температуру: {weather.temperature_2m:g} °C.")
        if not state.get("validation_passed", True):
            issues.append("Исправьте замечания валидатора.")
        score = 7 - len(issues) if issues else 10
        state.update(critic_score=score, critic_failed=False, critic_suggestions=issues)
        state["reasoning_log"].append(
            {"agent": self.name, "score": score, "suggestions": issues}
        )
        return state


class WeatherRuleEditor(BaseAgent):
    def __init__(self, reference: str):
        super().__init__("Editor")
        self.reference = reference

    async def process(self, state: AgentState) -> AgentState:
        issues = (
            state.get("critic_suggestions")
            or state.get("validator_errors")
            or state.get("validator_warnings")
        )
        changed = bool(issues and state["answer"] != self.reference)
        if changed:
            state["answer"] = self.reference
        state.update(editor_changed=changed, editor_failed=False)
        state["reasoning_log"].append(
            {"agent": self.name, "changed": changed, "skipped": not bool(issues)}
        )
        return state


class DemoRevisionEditor(BaseAgent):
    """Return two visibly flawed revisions for the supervised HITL walkthrough."""

    def __init__(self, weather: Weather):
        super().__init__("Editor")
        self.condition = weather.condition
        self.wrong_temperature = weather.temperature_2m + 10

    async def process(self, state: AgentState) -> AgentState:
        attempt = int(state["iteration"])
        lead = ("По прогнозу", "На улице будет")[attempt - 1]
        candidate = (
            f"{lead} {self.condition}. Температура {self.wrong_temperature:g} °C."
        )
        state.update(answer=candidate, editor_changed=True, editor_failed=False)
        state["reasoning_log"].append(
            {"agent": self.name, "attempt": attempt, "candidate": candidate}
        )
        return state
