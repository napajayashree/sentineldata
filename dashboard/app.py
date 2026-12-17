"""SentinelData control center.

streamlit run dashboard/app.py                                   # recorded run
SENTINEL_API=http://127.0.0.1:8787 streamlit run dashboard/app.py   # local or deployed API
"""

import json
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from backend import SNAPSHOT, connect

BLUE, GRID, MUTED = "#257de0", "#e4e4e4", "#666666"
STATES = {"PUBLISHED": ("#b6d5f8", "published"), "REVIEWED": ("#f2a600", "published, had an incident"), "QUARANTINED": ("#ec4647", "quarantined"),
          "FAILED": ("#8a1f20", "failed"), "RECALLED": ("#6a4ce2", "recalled")}  # fmt: skip
ICON = {"critical": "🔴", "high": "🟠", "warning": "🟡", "info": "🔵"}
WINDOWS = ["00-06", "06-12", "12-18", "18-24"]
RESULTS = Path(__file__).parent.parent / "docs" / "results"

st.set_page_config(page_title="SentinelData", page_icon="🛰️", layout="wide")
backend = connect()


def words(text: str) -> str:
    return text.replace("_", " ")


def style(fig: go.Figure, height: int) -> go.Figure:
    fig.update_layout(height=height, margin={"l": 10, "r": 10, "t": 10, "b": 10}, plot_bgcolor="white", paper_bgcolor="white",
                      font={"color": "#191919"}, legend={"orientation": "h", "y": 1.3, "x": 0}, hoverlabel={"bgcolor": "white"})  # fmt: skip
    fig.update_xaxes(showgrid=False, tickfont={"color": MUTED})
    fig.update_yaxes(gridcolor=GRID, zeroline=False, tickfont={"color": MUTED})
    return fig


def show(fig: go.Figure) -> None:
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})


def batch_frame() -> pd.DataFrame:
    frame = pd.DataFrame(backend.batches())
    if frame.empty:
        return frame
    frame[["dt", "window"]] = frame.batch_id.str.extract(r"(.+)-w(\d)")
    touched = {i["batch_id"] for i in backend.incidents()}
    frame["state"] = [
        "REVIEWED" if s == "PUBLISHED" and b in touched else s
        for s, b in zip(frame.status, frame.batch_id, strict=True)
    ]
    return frame


def overview_page() -> None:
    st.title("Data reliability control center")
    if not backend.live:
        st.caption("Recorded run: 4.7 million real NYC taxi trips, January to March 2021, replayed through the platform on "
                   "a local AWS emulation with 12 planted problems.")  # fmt: skip
    data, batches = backend.overview(), batch_frame()
    total = sum(data["batches"].values())
    cells = st.columns(4)
    cells[0].metric("Trips published", f"{data['rows_published']:,}")
    cells[1].metric("Batches live", f"{data['batches'].get('PUBLISHED', 0)} of {total}")
    cells[2].metric("Open incidents", data["incidents"]["open"])
    cells[3].metric("Incidents in total", data["incidents"]["total"])
    if batches.empty:
        st.info("No batches yet.")
        return

    st.subheader("Every batch")
    fig = go.Figure()
    for state, (color, label) in STATES.items():
        part = batches[batches.state == state]
        if len(part):
            rows = part.get("rows_published", pd.Series(0, index=part.index)).fillna(0)
            fig.add_scatter(x=part.dt, y=[WINDOWS[int(w)] for w in part.window], mode="markers", name=label, customdata=rows,
                            marker={"symbol": "square", "size": 10, "color": color},
                            hovertemplate="%{x}, %{y}<br>%{customdata:,.0f} rows published<extra>" + label + "</extra>")  # fmt: skip
    style(fig, 230)
    fig.update_yaxes(
        type="category", categoryorder="array", categoryarray=WINDOWS[::-1], showgrid=False, title="Window"
    )
    show(fig)

    left, right = st.columns(2)
    with left:
        st.subheader("Trips published per day")
        daily = batches.groupby("dt").rows_published.sum().reset_index()
        fig = go.Figure(
            go.Scatter(
                x=daily.dt,
                y=daily.rows_published,
                line={"color": BLUE, "width": 2},
                hovertemplate="%{x}<br>%{y:,.0f} trips<extra></extra>",
            )
        )
        show(style(fig, 280).update_yaxes(rangemode="tozero"))
    with right:
        st.subheader("Unusual trips per batch")
        st.caption("Share of rows the Isolation Forest finds unusual, daytime windows")
        part = batches[(batches.status == "PUBLISHED") & (batches.window != "0")].sort_values("batch_id")
        fig = go.Figure(go.Scatter(x=part.batch_id, y=part.unusual_share * 100, mode="markers", marker={"color": BLUE, "size": 6, "opacity": 0.6},
                                   hovertemplate="%{x}<br>%{y:.1f}%<extra></extra>"))  # fmt: skip
        style(fig, 245).update_yaxes(ticksuffix="%", rangemode="tozero")
        show(fig.update_xaxes(nticks=6))


def incident_page() -> None:
    st.title("Incidents")
    incidents = backend.incidents()
    if not incidents:
        st.success("No incidents.")
        return
    wanted = st.segmented_control("Status", ["Open", "Resolved", "All"], default="All")
    shown = [i for i in incidents if wanted in (None, "All") or i["status"] == wanted.upper()]
    if not shown:
        st.info("Nothing here.")
        return
    shown.sort(key=lambda i: (i["status"] != "OPEN", i["batch_id"]))
    labels = {i["incident_id"]: f"{ICON[i['severity']]} {i['title']}  ({i['status'].lower()})" for i in shown}
    chosen = st.selectbox("Incident", labels, format_func=labels.get)
    item = backend.incident(chosen)

    head, side = st.columns([3, 2], gap="large")
    with head:
        st.subheader(item["title"])
        st.write(
            f"{ICON[item['severity']]} **{item['severity']}**, {item['status'].lower()}. Decision: {words(item['decision'].lower())}."
        )
        st.write(item["causes"][0]["meaning"])
        st.markdown("**Evidence**")
        for fact in item["evidence"]:
            st.markdown(f"- `{fact['id']}` {fact['text']}")
        st.markdown("**Possible causes, best match first**")
        st.dataframe(pd.DataFrame([{"Cause": words(c["cause"]), "Match": c["strength"], "Based on": ", ".join(c["evidence"])} for c in item["causes"]]),
                     hide_index=True, column_config={"Match": st.column_config.ProgressColumn(min_value=0, max_value=1, format="%.2f")})  # fmt: skip
        if item.get("ai_explanation"):
            st.info(
                f"**Explanation by {item['ai_explanation']['model_id']}**\n\n{item['ai_explanation']['explanation']}"
            )
    with side:
        st.markdown("**Next step**")
        st.write(item["action"])
        st.markdown("**Affected downstream**")
        for asset in item["impact"]:
            via = f" through {', '.join(asset['via_columns'])}" if asset["via_columns"] else ""
            st.markdown(f"- **{asset['name']}** ({asset['owner']}): {asset['effect']}{via}")
        if not item["impact"]:
            st.write("Nothing.")
        st.markdown("**History**")
        for event in item.get("events", []):
            st.markdown(
                f"- {event['at'][11:19]} {event['actor'].split('/')[-1]}: {event['action']}"
                + (f". {event['note']}" if event["note"] else "")
            )
        proof = item.get("resolution", {}).get("verification")
        if proof:
            st.markdown("**Verified after recovery**")
            st.write(
                f"{proof['mart_trips']:,} trips and ${proof['mart_revenue_cents'] / 100:,.2f} for {proof['dt']} match the validated files."
            )
        if item["status"] == "OPEN":
            act(item)


def act(item: dict) -> None:
    st.divider()
    if not backend.live:
        st.caption("Release and dismiss work when the dashboard is connected to an API.")
        return
    note = st.text_input("Why? (kept in the audit trail)", key=f"note-{item['incident_id']}")
    release, dismiss = st.columns(2)
    for column, action, enabled in ((release, "release", item["releasable"]), (dismiss, "dismiss", True)):
        if column.button(action.capitalize(), disabled=not enabled or len(note.strip()) < 5, width="stretch"):
            try:
                backend.act(item["incident_id"], action, note)
                st.rerun()
            except RuntimeError as error:
                st.error(str(error))


def lineage_page() -> None:
    st.title("Lineage")
    st.caption(
        "Edges carry the columns a consumer reads, so a problem in one column is only reported to those who use it."
    )
    graph = backend.lineage()
    shade = {
        "dataset": "#cce3fd",
        "table": "#cce3fd",
        "dashboard": "#fde3d3",
        "report": "#fde3d3",
        "ml_model": "#d9f3ec",
    }
    hurt = {a["name"] for i in backend.incidents() if i["status"] == "OPEN" for a in i.get("impact", [])}
    lines = ["digraph {rankdir=LR; bgcolor=transparent; node [shape=box style=\"rounded,filled\" fontname=Helvetica color=white fontsize=12]; "
             "edge [color=\"#999999\" fontname=Helvetica fontsize=9 fontcolor=\"#666666\"];"]  # fmt: skip
    for name, node in graph["nodes"].items():
        border = ' color="#ec4647" penwidth=2' if name in hurt else ""
        lines.append(
            f'"{name}" [label="{name}\\n{words(node["type"])}, {node["owner"]}" fillcolor="{shade[node["type"]]}"{border}];'
        )
    for edge in graph["edges"]:
        label = "all" if edge["columns"] == "*" else "\\n".join(edge["columns"])
        lines.append(f'"{edge["from"]}" -> "{edge["to"]}" [label="{label}"];')
    st.graphviz_chart("\n".join([*lines, "}"]), width="stretch")
    st.caption("A red border marks assets touched by an open incident.")


def revenue_page() -> None:
    st.title("Revenue")
    st.caption("The downstream table the platform protects, from the recorded run.")
    frame = pd.read_parquet(SNAPSHOT / "daily_revenue.parquet")
    daily = frame.groupby("dt")[["trips", "revenue_cents"]].sum()
    cells = st.columns(3)
    cells[0].metric("Net revenue", f"${daily.revenue_cents.sum() / 1e8:,.1f} million")
    cells[1].metric("Trips", f"{daily.trips.sum():,}")
    cells[2].metric("Average per trip", f"${daily.revenue_cents.sum() / 100 / daily.trips.sum():.2f}")
    fig = go.Figure(
        go.Bar(
            x=daily.index,
            y=daily.revenue_cents / 1e8,
            marker={"color": BLUE, "cornerradius": 3},
            hovertemplate="%{x}<br>$%{y:.2f} million<extra></extra>",
        )
    )
    show(style(fig, 320).update_yaxes(title="Revenue per day, million USD"))
    zones = pd.read_parquet(SNAPSHOT / "zone_demand.parquet")
    st.subheader("Trips by hour and weekday")
    zones["day"] = pd.to_datetime(zones.dt).dt.dayofweek
    grid = zones.groupby(["day", "hour"]).trips.sum().unstack()
    scale = [[0, "#f3f8fe"], [0.5, "#84b9f3"], [1, "#0f4a96"]]
    fig = go.Figure(go.Heatmap(z=grid, x=list(grid.columns), y=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], colorscale=scale, xgap=2, ygap=2,
                               hovertemplate="%{y} %{x}:00<br>%{z:,.0f} trips<extra></extra>"))  # fmt: skip
    show(style(fig, 280).update_yaxes(autorange="reversed").update_xaxes(title="Hour"))


def results_page() -> None:
    st.title("Measured results")
    found, replay = (json.loads((RESULTS / f"{n}.json").read_text()) for n in ("detection", "replay"))
    full = found["configs"]["rules+statistics+model"]
    cells = st.columns(4)
    cells[0].metric("Recall", f"{full['recall']:.1%}")
    cells[1].metric("Precision", f"{full['precision']:.1%}")
    cells[2].metric("Right cause named", f"{found['diagnosis']['accuracy']:.1%}")
    cells[3].metric("Days equal to reference", f"{replay['days_equal_to_reference']} of {replay['days']}")
    st.caption(
        f"{found['failure_batches']} damaged and {found['clean_batches']} untouched batches from February and March 2021. Training used January only."
    )
    table = pd.DataFrame(found["scenarios"])
    table["scenario"] = table.scenario.map(words)
    percent = st.column_config.NumberColumn(format="percent")
    st.dataframe(table, hide_index=True, height=810, column_config={c: percent for c in table.columns[3:]})


pages = [st.Page(overview_page, title="Overview", icon="📊"), st.Page(incident_page, title="Incidents", icon="🚨"),
         st.Page(lineage_page, title="Lineage", icon="🕸️"), st.Page(revenue_page, title="Revenue", icon="💵"),
         st.Page(results_page, title="Results", icon="🎯")]  # fmt: skip
with st.sidebar:
    st.markdown("### SentinelData")
    st.caption("Connected to an API" if backend.live else "Showing a recorded run")
st.navigation(pages).run()
