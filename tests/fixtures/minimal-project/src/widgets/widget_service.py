class WidgetService:
    """Fixture service used by deterministic seam tests."""

    def create(self, name: str) -> dict[str, str]:
        return {"name": name}

