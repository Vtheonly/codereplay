"""A small calculator module used to demonstrate incremental commits."""


class Calculator:
    """Stateful calculator supporting basic arithmetic."""

    def __init__(self) -> None:
        self.history: list[tuple[str, float, float, float]] = []

    def add(self, a: float, b: float) -> float:
        result = a + b
        self._record("add", a, b, result)
        return result

    def subtract(self, a: float, b: float) -> float:
        result = a - b
        self._record("subtract", a, b, result)
        return result

    def multiply(self, a: float, b: float) -> float:
        result = a * b
        self._record("multiply", a, b, result)
        return result

    def divide(self, a: float, b: float) -> float:
        if b == 0:
            raise ValueError("Cannot divide by zero")
        result = a / b
        self._record("divide", a, b, result)
        return result

    def _record(self, op: str, a: float, b: float, result: float) -> None:
        self.history.append((op, a, b, result))

    def clear(self) -> None:
        self.history.clear()
