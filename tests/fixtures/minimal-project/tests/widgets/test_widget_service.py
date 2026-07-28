from src.widgets.widget_service import WidgetService


def test_widget_service_creates_named_widget():
    assert WidgetService().create("sample") == {"name": "sample"}

