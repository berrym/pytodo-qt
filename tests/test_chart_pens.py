"""Chart strokes should keep their pixel widths when the axes change scale."""

import pytest


@pytest.mark.parametrize(
    "widget_name, pens",
    [
        ("_TimelineTasksWidget", {"_est_pen": 1, "_pom_pen": 1, "_sw_pen": 1}),
        ("_TimelineDailyWidget", {"_pom_pen": 1, "_sw_pen": 1, "_trend_pen": 2}),
        ("_TimelineProductivityWidget", {"_pom_pen": 1, "_sw_pen": 1}),
        ("_TimelineAccuracyWidget", {"_ref_pen": 1}),
    ],
)
def test_timeline_pen_widths(qtbot, widget_name, pens):
    from pytodo_qt.gui.widgets import calendar_view

    widget = getattr(calendar_view, widget_name)()
    qtbot.addWidget(widget)
    for name, width in pens.items():
        pen = getattr(widget, name)
        assert pen.isCosmetic()
        assert pen.widthF() == width


def test_weekly_bar_outline(qtbot):
    import pyqtgraph as pg

    from pytodo_qt.gui.dialogs.focus_stats import WeeklyChartWidget

    chart = WeeklyChartWidget([("Mon", 2), ("Tue", 0)])
    qtbot.addWidget(chart)
    chart.show()
    plot = chart.findChild(pg.PlotWidget)
    (bar,) = [item for item in plot.getPlotItem().items if isinstance(item, pg.BarGraphItem)]
    assert bar.opts["pen"].isCosmetic()
    assert bar.opts["pen"].widthF() == 1
