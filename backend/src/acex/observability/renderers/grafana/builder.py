"""
Thin builders for Grafana dashboard JSON.

Panels reference a deterministic datasource UID (`acex-influxdb-0`,
matching the first backend-default InfluxDB output) so dashboards work
under sidecar/configmap provisioning and direct API push — neither
processes the `__inputs` placeholder pattern that Grafana's Import UI
uses. Users must ensure the matching datasource exists in Grafana
(generate it via /observability/grafana/datasources/{uid}).
"""

from acex.observability.renderers.grafana.datasources import datasource_uid

DEFAULT_DATASOURCE_UID = datasource_uid(0)


def grid_pos(x: int, y: int, w: int, h: int) -> dict:
    return {"x": x, "y": y, "w": w, "h": h}


def sql_target(query: str, ref_id: str = "A", result_format: str = "time_series") -> dict:
    """A SQL query of InfluxDB 3. As a time series, each text column besides `time` is a label of a series."""
    return {
        "refId": ref_id,
        "datasource": {"type": "influxdb", "uid": DEFAULT_DATASOURCE_UID},
        "rawSql": query,
        "rawQuery": True,
        "format": result_format,
    }


def timeseries_panel(
    panel_id: int,
    title: str,
    targets: list[dict],
    grid: dict,
    unit: str = "short",
    description: str | None = None,
    span_nulls: bool = False,
    stacked_bars: bool = False,
) -> dict:
    panel = {
        "id": panel_id,
        "type": "timeseries",
        "title": title,
        "datasource": {"type": "influxdb", "uid": DEFAULT_DATASOURCE_UID},
        "gridPos": grid,
        "targets": targets,
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "color": {"mode": "palette-classic"},
                "custom": {
                    "drawStyle": "line",
                    "lineInterpolation": "linear",
                    "fillOpacity": 10,
                    "showPoints": "never",
                    # A bucket narrower than the polling interval is empty between two samples.
                    "spanNulls": span_nulls,
                },
            },
            "overrides": [],
        },
        "options": {
            "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
    }
    if stacked_bars:
        custom = panel["fieldConfig"]["defaults"]["custom"]
        custom.update({"drawStyle": "bars", "fillOpacity": 80, "stacking": {"mode": "normal", "group": "A"}})
    if description:
        panel["description"] = description
    return panel


def stat_panel(
    panel_id: int,
    title: str,
    targets: list[dict],
    grid: dict,
    unit: str = "short",
    color_mode: str = "value",
    thresholds: list[dict] | None = None,
    description: str | None = None,
) -> dict:
    panel = {
        "id": panel_id,
        "type": "stat",
        "title": title,
        "datasource": {"type": "influxdb", "uid": DEFAULT_DATASOURCE_UID},
        "gridPos": grid,
        "targets": targets,
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "color": {"mode": "thresholds"},
                "thresholds": {
                    "mode": "absolute",
                    "steps": thresholds or [{"color": "green", "value": None}],
                },
            },
            "overrides": [],
        },
        "options": {
            "colorMode": color_mode,
            "graphMode": "area",
            "justifyMode": "auto",
            "textMode": "auto",
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
        },
    }
    if description:
        panel["description"] = description
    return panel


def bargauge_panel(
    panel_id: int,
    title: str,
    targets: list[dict],
    grid: dict,
    unit: str = "short",
    thresholds: list[dict] | None = None,
    limit: int = 10,
    description: str | None = None,
) -> dict:
    panel = {
        "id": panel_id,
        "type": "bargauge",
        "title": title,
        "datasource": {"type": "influxdb", "uid": DEFAULT_DATASOURCE_UID},
        "gridPos": grid,
        "targets": targets,
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "color": {"mode": "thresholds"},
                "thresholds": {
                    "mode": "absolute",
                    "steps": thresholds or [{"color": "green", "value": None}],
                },
            },
            "overrides": [],
        },
        "options": {
            "displayMode": "gradient",
            "orientation": "horizontal",
            "showUnfilled": True,
            "valueMode": "color",
            # The transformations below turn the series into one row per node; `values` shows a bar for each row.
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": True},
        },
        "transformations": [
            {"id": "reduce", "options": {"reducers": ["mean"]}},
            {"id": "sortBy", "options": {"sort": [{"field": "Mean", "desc": True}]}},
            {"id": "limit", "options": {"limitField": limit}},
        ],
    }
    if description:
        panel["description"] = description
    return panel


def state_timeline_panel(
    panel_id: int,
    title: str,
    targets: list[dict],
    grid: dict,
    unit: str = "short",
    thresholds: list[dict] | None = None,
    description: str | None = None,
    min_interval: str | None = None,
) -> dict:
    panel = {
        "id": panel_id,
        "type": "state-timeline",
        "title": title,
        "datasource": {"type": "influxdb", "uid": DEFAULT_DATASOURCE_UID},
        "gridPos": grid,
        "targets": targets,
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "color": {"mode": "thresholds"},
                "custom": {"fillOpacity": 80, "lineWidth": 0},
                "thresholds": {
                    "mode": "absolute",
                    "steps": thresholds or [{"color": "green", "value": None}],
                },
            },
            "overrides": [],
        },
        "options": {
            "mergeValues": False,
            "showValue": "never",
            "alignValue": "left",
            "rowHeight": 0.9,
            "legend": {"displayMode": "list", "placement": "bottom", "showLegend": False},
            "tooltip": {"mode": "single", "sort": "none"},
        },
    }
    if description:
        panel["description"] = description
    if min_interval:
        # The smallest bucket `$__interval` may take: a count per bucket is only meaningful when a bucket spans
        # more than one polling interval.
        panel["interval"] = min_interval
    return panel


def query_variable(
    name: str,
    query: str,
    label: str | None = None,
    multi: bool = True,
    include_all: bool = True,
    refresh: int = 1,
) -> dict:
    """A variable whose values a SQL query of InfluxDB 3 gives, one per row.

    refresh: 1 = on dashboard load, 2 = on time-range change.
    """
    var = {
        "name": name,
        "type": "query",
        "label": label or name.title(),
        "datasource": {"type": "influxdb", "uid": DEFAULT_DATASOURCE_UID},
        "query": {"query": query, "refId": "InfluxVariableQueryEditor-VariableQuery"},
        "definition": query,
        "refresh": refresh,
        "multi": multi,
        "includeAll": include_all,
        "options": [],
        "regex": "",
        "sort": 1,
    }
    if include_all:
        var["current"] = {"selected": True, "text": "All", "value": "$__all"}
    return var


def table_panel(
    panel_id: int,
    title: str,
    targets: list[dict],
    grid: dict,
    transformations: list[dict] | None = None,
    overrides: list[dict] | None = None,
    description: str | None = None,
    sort_by: str | None = None,
) -> dict:
    """A table; several targets of one row per key are joined into one table by `transformations`."""
    panel = {
        "id": panel_id,
        "type": "table",
        "title": title,
        "datasource": {"type": "influxdb", "uid": DEFAULT_DATASOURCE_UID},
        "gridPos": grid,
        "targets": targets,
        "fieldConfig": {
            "defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}, "noValue": "0"},
            "overrides": overrides or [],
        },
        "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
        "transformations": transformations or [],
    }
    if sort_by:
        panel["options"]["sortBy"] = [{"displayName": sort_by, "desc": True}]
    if description:
        panel["description"] = description
    return panel


def barchart_panel(
    panel_id: int,
    title: str,
    targets: list[dict],
    grid: dict,
    transformations: list[dict] | None = None,
    overrides: list[dict] | None = None,
    description: str | None = None,
    horizontal: bool = True,
) -> dict:
    """Stacked bars, one per row of a table: e.g. the changes of each region by their source."""
    panel = {
        "id": panel_id,
        "type": "barchart",
        "title": title,
        "datasource": {"type": "influxdb", "uid": DEFAULT_DATASOURCE_UID},
        "gridPos": grid,
        "targets": targets,
        "fieldConfig": {
            "defaults": {"color": {"mode": "palette-classic"}, "custom": {"fillOpacity": 80, "lineWidth": 0}},
            "overrides": overrides or [],
        },
        "options": {
            "orientation": "horizontal" if horizontal else "vertical",
            "stacking": "normal",
            "showValue": "auto",
            "barWidth": 0.8,
            "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
        "transformations": transformations or [],
    }
    if description:
        panel["description"] = description
    return panel


def row_panel(panel_id: int, title: str, y: int) -> dict:
    """A header that groups the panels under it."""
    return {
        "id": panel_id,
        "type": "row",
        "title": title,
        "collapsed": False,
        "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
        "panels": [],
    }


def sql_annotation(name: str, query: str, color: str, enable: bool = True) -> dict:
    """Events drawn over every time series, from a query of the columns `time`, `text` and `tags`."""
    return {
        "name": name,
        "datasource": {"type": "influxdb", "uid": DEFAULT_DATASOURCE_UID},
        "enable": enable,
        "iconColor": color,
        "target": sql_target(query, ref_id="Anno", result_format="table"),
    }


def dashboard_link(title: str, uid: str) -> dict:
    """A link at the top to another dashboard, keeping the time range and the variables they share."""
    return {
        "title": title,
        "type": "link",
        "url": f"/d/{uid}",
        "keepTime": True,
        "includeVars": True,
        "icon": "dashboard",
        "targetBlank": False,
        "asDropdown": False,
        "tags": [],
    }


def make_dashboard(
    uid: str,
    title: str,
    panels: list[dict],
    tags: list[str] | None = None,
    description: str | None = None,
    refresh: str = "30s",
    templating: list[dict] | None = None,
    annotations: list[dict] | None = None,
    links: list[dict] | None = None,
    time_from: str = "now-1h",
) -> dict:
    return {
        "uid": uid,
        "title": title,
        "description": description or "",
        "tags": tags or ["acex"],
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "refresh": refresh,
        "time": {"from": time_from, "to": "now"},
        "timepicker": {},
        "panels": panels,
        "templating": {"list": templating or []},
        "annotations": {"list": annotations or []},
        "links": links or [],
        "editable": False,
    }
