from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import pandas as pd
import streamlit as st


DEFAULT_DB_PATH = Path("database") / "esp_data.db"
CONSOLIDATED_TABLE = "consolidated_accounts"
TABLE1 = "table1_consolidated"
TABLE2 = "table2_consolidated"
TABLE3 = "table3_consolidated"

PIVOT_FIELDS = [
    "branch_name",
    "branch_group",
    "region",
    "branch_code",
    "product_type",
    "product_description",
    "payroll_group",
    "account_description",
    "account_status",
    "account_number",
    "expiry_year",
    "expiry_month",
    "design_code",
    "design_description",
    "card_number",
    "card_name",
    "card_status",
    "match_status",
    "mba_account_name",
    "mba_enrollment",
    "mba_status",
]

SLICER_SUGGESTIONS = [
    "product_description",
    "payroll_group",
    "account_status",
    "expiry_year",
    "expiry_month",
    "branch_group",
    "region",
    "account_number",
    "match_status",
    "mba_enrollment",
    "mba_status",
]

VALUE_METRICS = {
    "Account Volume (Distinct Account Number)": "COUNT(DISTINCT account_number)",
    "Record Count": "COUNT(*)",
    "Total Outstanding Balance": "SUM(COALESCE(outstanding_balance, 0))",
    "Average Outstanding Balance": "AVG(outstanding_balance)",
}

MONEY_METRICS = {
    "Total Outstanding Balance",
    "Average Outstanding Balance",
}


def format_number_for_metric(value: Any, value_metric: str) -> str:
    if pd.isna(value):
        return ""

    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)

    if value_metric in MONEY_METRICS:
        return f"{number:,.2f}"

    return f"{number:,.0f}"


def format_pivot_for_display(pivot: pd.DataFrame, value_metric: str):
    return pivot.style.format(
        lambda value: format_number_for_metric(value, value_metric)
    )


def format_raw_preview_for_display(data: pd.DataFrame) -> pd.DataFrame:
    display_data = data.copy()

    if "outstanding_balance" in display_data.columns:
        display_data["outstanding_balance"] = pd.to_numeric(
            display_data["outstanding_balance"],
            errors="coerce",
        ).map(lambda value: "" if pd.isna(value) else f"{value:,.2f}")

    return display_data




st.set_page_config(
    page_title="LANDBANK EMV Recarding Dashboard",
    page_icon=None,
    layout="wide",
)


def main() -> None:
    st.title("LANDBANK EMV Recarding Dashboard")

    with st.sidebar:
        st.header("Database")
        db_path = Path(st.text_input("SQLite DB Path", value=str(DEFAULT_DB_PATH)))
        if st.button("Refresh cached data"):
            st.cache_data.clear()
            st.rerun()

    if not db_path.exists():
        st.warning(f"Database not found: {db_path}")
        st.code(
            "\n".join(
                [
                    'python ingest_table1.py ".\\TABLE_1.xlsx"',
                    'python ingest_table2.py ".\\TABLE_2.xlsx"',
                    'python ingest_table3.py ".\\TABLE_3.xlsx"',
                    "streamlit run app.py",
                ]
            ),
            language="powershell",
        )
        return

    db_path_str = str(db_path)
    db_mtime = db_path.stat().st_mtime

    source_status = get_source_status(db_path_str, db_mtime)
    render_source_status(source_status)

    if not source_status["table1_exists"] or not source_status["table2_exists"] or not source_status["table3_exists"]:
        st.error("Both Table 1 and Table 2 and Table 3 must be ingested before building the dashboard.")
        st.code(
            "\n".join(
                [
                    'python ingest_table1.py ".\\TABLE_1.xlsx"',
                    'python ingest_table2.py ".\\TABLE_2.xlsx"',
                    'python ingest_table3.py ".\\TABLE_3.xlsx"',
                ]
            ),
            language="powershell",
        )
        return

    with st.sidebar:
        rebuild = st.button("Build / Rebuild Consolidated Table", type="primary")
    if rebuild:
        st.cache_data.clear()
        with st.spinner("Building consolidated table..."):
            build_consolidated_table(db_path_str)
        st.success("Done")
        st.rerun()
    
    consolidated_exists = table_exists_cached(db_path_str, db_mtime, CONSOLIDATED_TABLE)
    if not consolidated_exists:
        st.warning("Consolidated table not found yet. Click Build / Rebuild Consolidated Table.")
        return

    consolidated_stats = get_consolidated_stats(db_path_str, db_mtime)
    render_consolidated_stats(consolidated_stats)

    global_filters = render_slicers(db_path_str, db_mtime)

    tab_pivot, tab_raw, tab_charts = st.tabs(
        ["Dynamic Pivot", "Raw Data Preview", "Charts"]
    )

    with tab_pivot:
        pivot_state = render_dynamic_pivot(db_path_str, db_mtime, global_filters)
        st.session_state["current_pivot_state"] = pivot_state

    with tab_raw:
        render_raw_preview(db_path_str, db_mtime, global_filters)

    with tab_charts:
        render_charts()


def render_source_status(source_status: Dict[str, Any]) -> None:
    col1, col2, col3, col4 = st.columns(4)
    with col1:
        st.metric("Table 1 Rows", f"{source_status['table1_rows']:,}")
    with col2:
        st.metric("Table 2 Rows", f"{source_status['table2_rows']:,}")
    with col3:
        st.metric("Table 3 Rows", f"{source_status['table3_rows']:,}")
    with col4:
        status = "Ready" if source_status["table1_exists"] and source_status["table2_exists"] and source_status["table3_exists"] else "Missing"
        st.metric("Source Tables", status)


def render_consolidated_stats(stats: Dict[str, Any]) -> None:
    col1, col2, col3, col4 = st.columns(4)
    with col1:
        st.metric("Consolidated Rows", f"{stats['total_rows']:,}")
    with col2:
        st.metric("Distinct Accounts", f"{stats['distinct_accounts']:,}")
    with col3:
        st.metric("Matched to Table 1", f"{stats['matched_rows']:,}")
    with col4:
        st.metric("No Match in Table 1", f"{stats['unmatched_rows']:,}")


def render_slicers(db_path: str, db_mtime: float) -> Dict[str, List[str]]:
    st.subheader("Filters")
    st.caption("These filters apply to the pivot table, raw preview, and charts.")

    selected_fields = st.multiselect(
        "Choose filter fields",
        options=PIVOT_FIELDS,
        default=[],
        placeholder="Example: payroll_group, expiry_year, account_status",
    )

    if not selected_fields:
        st.caption("Suggested filters: " + ", ".join(SLICER_SUGGESTIONS))
        return {}

    filters: Dict[str, List[str]] = {}
    filter_columns = st.columns(min(len(selected_fields), 3))

    for idx, field in enumerate(selected_fields):
        with filter_columns[idx % len(filter_columns)]:
            search_text = st.text_input(
                f"Search {field}",
                value="",
                key=f"slicer_search_{field}",
            )
            values = get_distinct_values_cached(
                db_path=db_path,
                db_mtime=db_mtime,
                table_name=CONSOLIDATED_TABLE,
                column=field,
                search_text=search_text.strip(),
                limit=500,
            )
            selected_values = st.multiselect(
                field,
                options=values,
                default=[],
                key=f"slicer_values_{field}",
            )
            if selected_values:
                filters[field] = selected_values

    return filters


def render_dynamic_pivot(
    db_path: str,
    db_mtime: float,
    filters: Dict[str, List[str]],
) -> Dict[str, Any]:
    st.subheader("Dynamic Pivot")

    left, right = st.columns([1, 3])
    with left:
        row_fields = st.multiselect(
            "Rows",
            options=PIVOT_FIELDS,
            default=["account_status"],
            help="Example: product_description, payroll_group, account_status",
        )
        column_fields = st.multiselect(
            "Columns",
            options=PIVOT_FIELDS,
            default=["expiry_year"],
            help="Example: expiry_year or expiry_month",
        )
        value_metric = st.selectbox(
            "Values",
            options=list(VALUE_METRICS.keys()),
            index=0,
        )
        max_rows = st.number_input(
            "Max grouped rows before pivot",
            min_value=1000,
            max_value=250000,
            value=250000,
            step=1000,
        )

        with st.expander("Active Filters"):
            if filters:
                for field, values in filters.items():
                    st.write(f"{field}: {len(values)} selected")
            else:
                st.caption("No filters selected.")

    with right:
        if not row_fields and not column_fields:
            st.info("Select at least one Row or Column field.")
            return {}

        query, params = build_aggregate_query(
            row_fields=row_fields,
            column_fields=column_fields,
            filters=filters,
            value_metric=value_metric,
            limit=int(max_rows),
        )

        with st.expander("SQL Preview"):
            st.code(query, language="sql")

        grouped_data = run_query_cached(db_path, db_mtime, query, tuple(params))
        if grouped_data.empty:
            st.warning("No data found for the selected pivot/filter setup.")
            return {}

        # pivot = build_pivot_dataframe(grouped_data, row_fields, column_fields)
        # st.dataframe(pivot, use_container_width=True)

        pivot = build_pivot_dataframe(grouped_data, row_fields, column_fields)
        # st.dataframe(format_pivot_for_display(pd.pivot, value_metric), use_container_width=True)
        st.dataframe(format_pivot_for_display(pivot, value_metric), use_container_width=True)

        csv_data = pivot.to_csv(index=True).encode("utf-8-sig")
        st.download_button(
            "Download Pivot CSV",
            data=csv_data,
            file_name="consolidated_dynamic_pivot.csv",
            mime="text/csv",
        )

        chart_data = build_chart_dataframe(grouped_data, row_fields, column_fields)
        return {
            "pivot": pivot,
            "chart_data": chart_data,
            "row_fields": list(row_fields),
            "column_fields": list(column_fields),
            "value_metric": value_metric,
        }


def render_raw_preview(
    db_path: str,
    db_mtime: float,
    filters: Dict[str, List[str]],
) -> None:
    st.subheader("Raw Consolidated Preview")

    default_columns = [
        "branch_name",
        "branch_group",
        "product_type",
        "product_description",
        "payroll_group",
        "account_status",
        "account_number",
        "outstanding_balance",
        "expiry_year",
        "expiry_month",
        "design_code",
        "card_number",
        "card_name",
        "card_status",
        "match_status",
        "mba_account_name",
        "mba_enrollment",
        "mba_status",
    ]

    selected_columns = st.multiselect(
        "Columns to preview",
        options=PIVOT_FIELDS + ["outstanding_balance"],
        default=[col for col in default_columns if col in PIVOT_FIELDS + ["outstanding_balance"]],
    )
    preview_limit = st.number_input(
        "Preview rows",
        min_value=10,
        max_value=250000,
        value=250000,
        step=10,
    )

    if not selected_columns:
        st.info("Select at least one column.")
        return

    where_sql, params = build_where_clause(filters)
    query = (
        f"SELECT {', '.join(quote_ident(col) for col in selected_columns)} "
        f"FROM {quote_ident(CONSOLIDATED_TABLE)} {where_sql} LIMIT ?"
    )
    params.append(int(preview_limit))

    import io

    data = run_query_cached(db_path, db_mtime, query, tuple(params))

    st.dataframe(
        format_raw_preview_for_display(data),
        use_container_width=True
    )

    excel_buffer = io.BytesIO()

    with pd.ExcelWriter(excel_buffer, engine="openpyxl") as writer:
        data.to_excel(
            writer,
            index=False,
            sheet_name="RawData"
    )

    st.download_button(
        label="📥 Download Excel",
        data=excel_buffer.getvalue(),
        file_name="raw_data_preview.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )    

    excel_buffer = io.BytesIO()

    with pd.ExcelWriter(excel_buffer, engine="openpyxl") as writer:
        pivot.to_excel(
            writer,
            sheet_name="Pivot"
    )

    st.download_button(
        "📥 Download Pivot Excel",
        data=excel_buffer.getvalue(),
        file_name="pivot_report.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
)

def render_charts() -> None:
    st.subheader("Charts")
    pivot_state = st.session_state.get("current_pivot_state", {})

    if not pivot_state or "chart_data" not in pivot_state:
        st.info("Build a pivot first. Charts will follow the current pivot settings.")
        return

    chart_data = pivot_state["chart_data"].copy()
    if chart_data.empty:
        st.warning("No chart data available.")
        return

    chart_data["label"] = chart_data["label"].astype(str)
    metric_name = pivot_state.get("value_metric", "Value")

    st.caption(f"Chart value: {metric_name}")
    left, right = st.columns(2)

    with left:
        st.markdown("Bar Chart")
        st.bar_chart(chart_data.set_index("label")["value"])

    with right:
        st.markdown("Line Chart")
        st.line_chart(chart_data.set_index("label")["value"])


def build_consolidated_table(db_path: str) -> None:
        with sqlite3.connect(db_path, timeout=60) as conn:
            configure_sqlite(conn)
            ensure_source_indexes(conn)

        conn.execute(f"DROP TABLE IF EXISTS {quote_ident(CONSOLIDATED_TABLE)}")
        conn.commit()

        conn.execute(
            f"""
            CREATE TABLE {quote_ident(CONSOLIDATED_TABLE)} AS
            WITH table1_dedup AS (
                SELECT
                    source_file,
                    source_sheet,
                    acct_number,
                    LTRIM(acct_number, '0') AS acct_key,
                    exp_year,
                    exp_month,
                    branch_group_name,
                    region,
                    branch_code,
                    branch_name,
                    design_code,
                    description,
                    card_number2,
                    account_name,
                    status_description,
                    ROW_NUMBER() OVER (
                        PARTITION BY LTRIM(acct_number, '0')
                        ORDER BY
                            CAST(COALESCE(exp_year, '0') AS INTEGER) DESC,
                            exp_month DESC,
                            source_sheet DESC
                    ) AS rn
                FROM {quote_ident(TABLE1)}
                WHERE acct_number IS NOT NULL
            )
            SELECT
                t2.source_file AS table2_source_file,
                t2.source_sheet AS table2_source_sheet,
                t1.source_file AS table1_source_file,
                t1.source_sheet AS table1_source_sheet,
                t2.branch_name AS branch_name,
                COALESCE(t2.branch_group, t1.branch_group_name) AS branch_group,
                COALESCE(t2.region, t1.region) AS region,
                COALESCE(t2.branch_code, t1.branch_code) AS branch_code,
                t2.product_type_code AS product_type,
                t2.product_description AS product_description,
                CASE
                    WHEN UPPER(COALESCE(t2.product_description, '')) LIKE '%PAYROLL%'
                        THEN 'PAYROLL'
                    ELSE 'NON-PAYROLL'
                END AS payroll_group,
                t2.account_description AS account_description,
                t2.account_status AS account_status,
                t2.account_number AS account_number,
                LTRIM(t2.account_number, '0') AS account_key,
                CAST(REPLACE(COALESCE(t2.outstanding_balance, '0'), ',', '') AS REAL)
                    AS outstanding_balance,
                t1.exp_year AS expiry_year,
                t1.exp_month AS expiry_month,
                t1.design_code AS design_code,
                t1.description AS design_description,
                t1.card_number2 AS card_number,
                t1.account_name AS card_name,
                t1.status_description AS card_status,
                t3.account_name AS mba_account_name,
                t3.mba_enrollment,
                t3.mba_status,
                CASE
                    WHEN t1.acct_number IS NULL THEN 'NO MATCH IN TABLE 1'
                    ELSE 'MATCHED'
                END AS match_status
            
            FROM {quote_ident(TABLE2)} t2
                LEFT JOIN table1_dedup t1
                ON LTRIM(t2.account_number, '0') = t1.acct_key
                AND t1.rn = 1
                
                LEFT JOIN {quote_ident(TABLE3)} t3
                ON LTRIM(t2.account_number, '0') =
                LTRIM(t3.account_number, '0')
            """
        )

        create_consolidated_indexes(conn)
        conn.commit()

        

def configure_sqlite(conn):
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA busy_timeout=60000;")


def ensure_source_indexes(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_{TABLE1}_acct_norm
        ON {quote_ident(TABLE1)} (LTRIM(acct_number, '0'))
        """
    )
    conn.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_{TABLE2}_acct_norm
        ON {quote_ident(TABLE2)} (LTRIM(account_number, '0'))
        """
    )
    conn.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_{TABLE2}_product_desc
        ON {quote_ident(TABLE2)} (product_description)
        """
    )
    conn.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_{TABLE1}_expiry
        ON {quote_ident(TABLE1)} (exp_year, exp_month)
        """
    )
    conn.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_{TABLE3}_acct
        ON {quote_ident(TABLE3)} (LTRIM(account_number,'0'))
        """
    )
    conn.commit()


def create_consolidated_indexes(conn: sqlite3.Connection) -> None:
    index_columns = [
        "account_number",
        "account_key",
        "branch_group",
        "branch_code",
        "product_type",
        "product_description",
        "payroll_group",
        "account_status",
        "expiry_year",
        "expiry_month",
        "match_status"
        "mba_enrollment",
        "mba_status",
    ]
    for column in index_columns:
        conn.execute(
            f"""
            CREATE INDEX IF NOT EXISTS idx_{CONSOLIDATED_TABLE}_{column}
            ON {quote_ident(CONSOLIDATED_TABLE)} ({quote_ident(column)})
            """
        )


def build_aggregate_query(
    row_fields: Sequence[str],
    column_fields: Sequence[str],
    filters: Dict[str, List[str]],
    value_metric: str,
    limit: int,
) -> Tuple[str, List[Any]]:
    group_fields = list(row_fields) + list(column_fields)
    select_fields = [quote_ident(field) for field in group_fields]
    group_sql = ", ".join(select_fields)
    measure_sql = VALUE_METRICS[value_metric]
    where_sql, params = build_where_clause(filters)

    if group_fields:
        query = f"""
        SELECT
            {group_sql},
            {measure_sql} AS pivot_value
        FROM {quote_ident(CONSOLIDATED_TABLE)}
        {where_sql}
        GROUP BY {group_sql}
        ORDER BY {group_sql}
        LIMIT ?
        """
    else:
        query = f"""
        SELECT
            {measure_sql} AS pivot_value
        FROM {quote_ident(CONSOLIDATED_TABLE)}
        {where_sql}
        LIMIT ?
        """

    params.append(limit)
    return query, params


def build_where_clause(filters: Dict[str, List[str]]) -> Tuple[str, List[Any]]:
    if not filters:
        return "", []

    clauses = []
    params: List[Any] = []
    for field, selected_values in filters.items():
        placeholders = ", ".join("?" for _ in selected_values)
        clauses.append(f"{quote_ident(field)} IN ({placeholders})")
        params.extend(selected_values)

    return "WHERE " + " AND ".join(clauses), params


def build_pivot_dataframe(
    data: pd.DataFrame,
    row_fields: Sequence[str],
    column_fields: Sequence[str],
) -> pd.DataFrame:
    if row_fields and column_fields:
        pivot = data.pivot_table(
            index=list(row_fields),
            columns=list(column_fields),
            values="pivot_value",
            aggfunc="sum",
            fill_value=0,
        )
        pivot["Grand Total"] = pivot.sum(axis=1)
        total_row = pivot.sum(axis=0).to_frame().T
        if len(row_fields) > 1:
            total_row.index = pd.MultiIndex.from_tuples(
                [("Grand Total", *[""] * (len(row_fields) - 1))],
                names=pivot.index.names,
            )
        else:
            total_row.index = pd.Index(["Grand Total"], name=pivot.index.name)
        return pd.concat([pivot, total_row])

    if row_fields:
        pivot = data.set_index(list(row_fields))[["pivot_value"]]
        pivot = pivot.rename(columns={"pivot_value": "Grand Total"})
        total = pd.DataFrame(
            {"Grand Total": [pivot["Grand Total"].sum()]},
            index=pd.Index(["Grand Total"]),
        )
        return pd.concat([pivot, total])

    if column_fields:
        pivot = data.pivot_table(
            columns=list(column_fields),
            values="pivot_value",
            aggfunc="sum",
            fill_value=0,
        )
        pivot.index = pd.Index(["Grand Total"])
        return pivot

    return data


def build_chart_dataframe(
    data: pd.DataFrame,
    row_fields: Sequence[str],
    column_fields: Sequence[str],
) -> pd.DataFrame:
    group_fields = list(row_fields) or list(column_fields)
    if not group_fields:
        return pd.DataFrame({"label": ["Total"], "value": [data["pivot_value"].sum()]})

    chart = data.groupby(group_fields, dropna=False)["pivot_value"].sum().reset_index()
    if len(group_fields) == 1:
        chart["label"] = chart[group_fields[0]].astype(str)
    else:
        chart["label"] = chart[group_fields].astype(str).agg(" | ".join, axis=1)

    chart = chart[["label", "pivot_value"]].rename(columns={"pivot_value": "value"})
    return chart.sort_values("value", ascending=False).head(50)


@st.cache_data(show_spinner=False)
def get_source_status(db_path: str, db_mtime: float) -> Dict[str, Any]:
    with sqlite3.connect(db_path, timeout=60) as conn:
        configure_sqlite(conn)
        table1_exists = table_exists(conn, TABLE1)
        table2_exists = table_exists(conn, TABLE2)
        table3_exists = table_exists(conn, TABLE3)
        table1_rows = get_count(conn, TABLE1) if table1_exists else 0
        table2_rows = get_count(conn, TABLE2) if table2_exists else 0
        table3_rows = get_count(conn, TABLE3) if table3_exists else 0

    return {
        "table1_exists": table1_exists,
        "table2_exists": table2_exists,
        "table3_exists": table3_exists,
        "table1_rows": table1_rows,
        "table2_rows": table2_rows,
        "table3_rows": table3_rows,
    }


@st.cache_data(show_spinner=False)
def get_consolidated_stats(db_path: str, db_mtime: float) -> Dict[str, Any]:
    with sqlite3.connect(db_path, timeout=60) as conn:
        row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_rows,
                COUNT(DISTINCT account_number) AS distinct_accounts,
                SUM(CASE WHEN match_status = 'MATCHED' THEN 1 ELSE 0 END) AS matched_rows,
                SUM(CASE WHEN match_status = 'NO MATCH IN TABLE 1' THEN 1 ELSE 0 END)
                    AS unmatched_rows
            FROM {quote_ident(CONSOLIDATED_TABLE)}
            """
        ).fetchone()

    return {
        "total_rows": row[0] or 0,
        "distinct_accounts": row[1] or 0,
        "matched_rows": row[2] or 0,
        "unmatched_rows": row[3] or 0,
    }


@st.cache_data(show_spinner=False)
def table_exists_cached(db_path: str, db_mtime: float, table_name: str) -> bool:
    with sqlite3.connect(db_path, timeout=60) as conn:
        configure_sqlite(conn)
        return table_exists(conn, table_name)


@st.cache_data(show_spinner=False)
def get_distinct_values_cached(
    db_path: str,
    db_mtime: float,
    table_name: str,
    column: str,
    search_text: str,
    limit: int = 500,
) -> List[str]:
    params: List[Any] = []
    search_sql = ""
    if search_text:
        search_sql = f"AND {quote_ident(column)} LIKE ?"
        params.append(f"%{search_text}%")

    params.append(limit)
    query = f"""
    SELECT DISTINCT {quote_ident(column)} AS value
    FROM {quote_ident(table_name)}
    WHERE {quote_ident(column)} IS NOT NULL
    {search_sql}
    ORDER BY {quote_ident(column)}
    LIMIT ?
    """

    with sqlite3.connect(db_path, timeout=60) as conn:
        rows = conn.execute(query, params).fetchall()
    return [row[0] for row in rows]


@st.cache_data(show_spinner=True)
def run_query_cached(
    db_path: str,
    db_mtime: float,
    query: str,
    params: Tuple[Any, ...],
) -> pd.DataFrame:
    with sqlite3.connect(db_path, timeout=60) as conn:
        configure_sqlite(conn)
        return pd.read_sql_query(query, conn, params=list(params))


def table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def get_count(conn: sqlite3.Connection, table_name: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {quote_ident(table_name)}").fetchone()[0]


def quote_ident(value: str) -> str:
    if not value.replace("_", "").isalnum():
        raise ValueError(f"Unsafe identifier: {value}")
    return f'"{value}"'


if __name__ == "__main__":
    main()