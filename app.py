from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from html import escape
from typing import Final

import pandas as pd
import plotly.express as px
import psycopg
import streamlit as st
from psycopg import sql
from psycopg.rows import dict_row

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

st.set_page_config(
    page_title="TDB bénéficiaires - Projets 124 et 138CHA",
    layout="wide",
)

logging.basicConfig(level=logging.INFO)
LOGGER = logging.getLogger("beneficiary_dashboard")

K_MIN: Final[int] = 5
FAO_BLUE: Final[str] = "#116AAB"
FAO_LIGHT_BLUE: Final[str] = "#E5ECF4"
FAO_DARK_GRAY: Final[str] = "#545454"
FAO_LIGHT_GRAY: Final[str] = "#F2F2F2"
FAO_ORANGE: Final[str] = "#F58320"
FAO_LEGEND_BLUE: Final[str] = "#1C4767"
FAO_CHART_COLORS: Final[list[str]] = [
    FAO_BLUE,
    FAO_LEGEND_BLUE,
    FAO_ORANGE,
    "#6F9FC5",
    "#7EB26D",
    "#A66CB5",
    FAO_DARK_GRAY,
]


@dataclass(frozen=True)
class ProjectColumns:
    """Colonnes autorisées pour une table projet.

    L'ordre est important : lorsqu'un même champ existe dans plusieurs versions
    du formulaire, la première valeur non vide est utilisée.
    """

    registration_date: tuple[str, ...]
    identifier: tuple[str, ...]
    gender: tuple[str, ...]
    age: tuple[str, ...]
    birth_date: tuple[str, ...]
    household_size: tuple[str, ...]
    region: tuple[str, ...]
    district: tuple[str, ...]
    commune: tuple[str, ...]
    fokontany: tuple[str, ...]
    village: tuple[str, ...]
    activity: tuple[str, ...]
    female_total: tuple[str, ...]
    male_total: tuple[str, ...]


@dataclass(frozen=True)
class ProjectConfig:
    code: str
    label: str
    database_secret: str
    table_secret: str
    default_table: str
    columns: ProjectColumns


PROJECTS: Final[dict[str, ProjectConfig]] = {
    "Projet 124": ProjectConfig(
        code="124",
        label="Projet 124",
        database_secret="DB_BENEF124",
        table_secret="TABLE_BENEF124",
        default_table="public.benef_124",
        columns=ProjectColumns(
            registration_date=("registered_at",),
            identifier=("submission_uuid", "system_id"),
            gender=("beneficiary_gender",),
            age=("beneficiary_age",),
            birth_date=(),
            household_size=("hh_size",),
            region=("region_name",),
            district=("district_name",),
            commune=("commune_name",),
            fokontany=("pactes_satellite_fkt", "pactes_center_fkt"),
            village=("village_name",),
            activity=("hh_main_activity",),
            female_total=("female_total",),
            male_total=("male_total",),
        ),
    ),
    "Projet 138CHA": ProjectConfig(
        code="138cha",
        label="Projet 138CHA",
        database_secret="DB_BENEF138CHA",
        table_secret="TABLE_BENEF138CHA",
        default_table="public.benef_138cha",
        columns=ProjectColumns(
            registration_date=("date_de_l_enregistrement",),
            identifier=("uuid",),
            gender=(
                "sexe_du_beneficiaire_2",
                "sexe_du_beneficiaire",
                "beneficiary_gender_preload",
            ),
            age=("age_du_beneficiaire",),
            birth_date=(
                "date_de_naissance_du_beneficiaire_2",
                "date_de_naissance_du_beneficiaire",
                "beneficiary_date_of_birth_preload",
            ),
            household_size=("hh_size",),
            region=("region",),
            district=("district", "name_district"),
            commune=("commune", "name_commune"),
            fokontany=("fokontany", "name_fokontany"),
            village=("village",),
            activity=("principale_source_de_revenu", "hh_source_income_preload"),
            female_total=("total_number_female",),
            male_total=("total_number_male",),
        ),
    ),
}

EXPECTED_COLUMNS: Final[dict[str, list[str]]] = {
    "kpis": [
        "registrations",
        "represented_people",
        "mean_hh_size",
        "female_beneficiary_pct",
    ],
    "trend": ["registration_date", "registrations"],
    "demography": ["gender_group", "age_group", "registrations"],
    "geography": ["district", "commune", "registrations"],
    "activity": ["activity", "registrations"],
    "quality": [
        "metric_label",
        "issue_count",
        "issue_rate_pct",
        "suppressed_small_cell",
    ],
}

QUALIFIED_TABLE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*$"
)
NUMERIC_TYPES: Final[set[str]] = {
    "smallint",
    "integer",
    "bigint",
    "decimal",
    "numeric",
    "real",
    "double precision",
}
DATE_TYPES: Final[set[str]] = {
    "date",
    "timestamp without time zone",
    "timestamp with time zone",
}


class ConfiguredTableMissing(RuntimeError):
    pass


class InvalidTableName(ValueError):
    pass


class SchemaMismatch(RuntimeError):
    pass


# -----------------------------------------------------------------------------
# Data access
# -----------------------------------------------------------------------------


def setting(name: str, default: str | None = None) -> str | None:
    """Read a Streamlit secret, then an environment variable, without displaying it."""
    try:
        value = st.secrets.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    except Exception:
        pass
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def project_connection(config: ProjectConfig) -> tuple[str | None, str]:
    return (
        setting(config.database_secret),
        setting(config.table_secret, config.default_table) or config.default_table,
    )


def split_table_name(qualified_table: str) -> tuple[str, str]:
    if not QUALIFIED_TABLE_PATTERN.fullmatch(qualified_table):
        raise InvalidTableName(
            "Le nom de table doit respecter le format schema.table, par exemple "
            "public.benef_124."
        )
    schema_name, table_name = qualified_table.split(".", maxsplit=1)
    return schema_name, table_name


def table_identifier(qualified_table: str) -> sql.Composed:
    schema_name, table_name = split_table_name(qualified_table)
    return sql.Identifier(schema_name) + sql.SQL(".") + sql.Identifier(table_name)


def empty_result(name: str) -> pd.DataFrame:
    return pd.DataFrame(columns=EXPECTED_COLUMNS[name])


def table_columns(
    conn: psycopg.Connection, qualified_table: str
) -> dict[str, str]:
    schema_name, table_name = split_table_name(qualified_table)
    rows = conn.execute(
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
        """,
        (schema_name, table_name),
    ).fetchall()
    if not rows:
        raise ConfiguredTableMissing(qualified_table)
    return {str(row["column_name"]): str(row["data_type"]) for row in rows}


def available_columns(
    columns: dict[str, str], candidates: tuple[str, ...]
) -> list[str]:
    lower_to_actual = {name.lower(): name for name in columns}
    return [
        lower_to_actual[candidate.lower()]
        for candidate in candidates
        if candidate.lower() in lower_to_actual
    ]


def validate_project_columns(
    config: ProjectConfig, columns: dict[str, str]
) -> None:
    """Fail with a precise message instead of silently using another form field."""
    fields = config.columns
    required = {
        "date d'enregistrement": fields.registration_date,
        "identifiant": fields.identifier,
        "sexe": fields.gender,
        "taille du ménage": fields.household_size,
        "district": fields.district,
        "commune": fields.commune,
        "activité principale": fields.activity,
    }
    missing = [
        label
        for label, candidates in required.items()
        if not available_columns(columns, candidates)
    ]
    if not (
        available_columns(columns, fields.age)
        or available_columns(columns, fields.birth_date)
    ):
        missing.append("âge ou date de naissance")
    if missing:
        raise SchemaMismatch(
            f"Colonnes attendues absentes pour {config.label}: " + ", ".join(missing)
        )


def column_ref(name: str) -> sql.Identifier:
    return sql.Identifier(name)


def text_value(column_name: str) -> sql.Composed:
    return sql.SQL("NULLIF(BTRIM({col}::text), '')").format(col=column_ref(column_name))


def numeric_value(column_name: str, data_type: str) -> sql.Composable:
    col = column_ref(column_name)
    if data_type in NUMERIC_TYPES:
        return sql.SQL("{col}::numeric").format(col=col)
    return sql.SQL(
        "CASE WHEN REPLACE(BTRIM({col}::text), ',', '.') "
        "~ '^-?[0-9]+([.][0-9]+)?$' "
        "THEN REPLACE(BTRIM({col}::text), ',', '.')::numeric END"
    ).format(col=col)


def date_value(column_name: str, data_type: str) -> sql.Composable:
    col = column_ref(column_name)
    if data_type in DATE_TYPES:
        return sql.SQL("{col}::date").format(col=col)
    if data_type in NUMERIC_TYPES:
        return sql.SQL("(DATE '1899-12-30' + ({col})::integer)").format(col=col)
    return sql.SQL(
        "CASE WHEN BTRIM({col}::text) ~ '^\\d{{4}}-\\d{{2}}-\\d{{2}}' "
        "THEN SUBSTRING(BTRIM({col}::text) FROM 1 FOR 10)::date END"
    ).format(col=col)


def coalesce_expressions(
    expressions: list[sql.Composable], cast_if_empty: str
) -> sql.Composable:
    if not expressions:
        return sql.SQL(f"NULL::{cast_if_empty}")
    if len(expressions) == 1:
        return expressions[0]
    return sql.SQL("COALESCE({values})").format(values=sql.SQL(", ").join(expressions))


def text_expression(
    columns: dict[str, str], candidates: tuple[str, ...]
) -> sql.Composable:
    return coalesce_expressions(
        [text_value(name) for name in available_columns(columns, candidates)],
        "text",
    )


def numeric_expression(
    columns: dict[str, str], candidates: tuple[str, ...]
) -> sql.Composable:
    return coalesce_expressions(
        [
            numeric_value(name, columns[name])
            for name in available_columns(columns, candidates)
        ],
        "numeric",
    )


def date_expression(
    columns: dict[str, str], candidates: tuple[str, ...]
) -> sql.Composable:
    return coalesce_expressions(
        [date_value(name, columns[name]) for name in available_columns(columns, candidates)],
        "date",
    )


def age_expression(config: ProjectConfig, columns: dict[str, str]) -> sql.Composable:
    direct_age = numeric_expression(columns, config.columns.age)
    if not available_columns(columns, config.columns.birth_date):
        return direct_age
    birth_date = date_expression(columns, config.columns.birth_date)
    registration_date = date_expression(columns, config.columns.registration_date)
    calculated_age = sql.SQL(
        "EXTRACT(YEAR FROM AGE({registration_date}, {birth_date}))::numeric"
    ).format(registration_date=registration_date, birth_date=birth_date)
    return sql.SQL("COALESCE({direct_age}, {calculated_age})").format(
        direct_age=direct_age,
        calculated_age=calculated_age,
    )


def build_kpi_query(
    config: ProjectConfig, qualified_table: str, columns: dict[str, str]
) -> sql.Composed:
    table = table_identifier(qualified_table)
    hh = numeric_expression(columns, config.columns.household_size)
    gender = text_expression(columns, config.columns.gender)
    return sql.SQL(
        "WITH source AS ("
        "SELECT {hh} AS hh_size, LOWER({gender}) AS gender_value FROM {table}) "
        "SELECT COUNT(*)::bigint AS registrations, "
        "COALESCE(SUM(hh_size), 0)::bigint AS represented_people, "
        "AVG(hh_size) AS mean_hh_size, "
        "100.0 * COUNT(*) FILTER (WHERE gender_value "
        "IN ('f', 'femme', 'female', 'vehivavy')) / NULLIF(COUNT(*), 0) "
        "AS female_beneficiary_pct FROM source"
    ).format(
        hh=hh,
        gender=gender,
        table=table,
    )


def build_trend_query(
    config: ProjectConfig, qualified_table: str, columns: dict[str, str]
) -> sql.Composed:
    date_expr = date_expression(columns, config.columns.registration_date)
    return sql.SQL(
        "WITH source AS (SELECT {date_expr} AS registration_date FROM {table}) "
        "SELECT registration_date, COUNT(*)::bigint AS registrations "
        "FROM source WHERE registration_date IS NOT NULL "
        "GROUP BY registration_date HAVING COUNT(*) >= {k_min} "
        "ORDER BY registration_date"
    ).format(
        date_expr=date_expr,
        table=table_identifier(qualified_table),
        k_min=sql.Literal(K_MIN),
    )


def build_demography_query(
    config: ProjectConfig, qualified_table: str, columns: dict[str, str]
) -> sql.Composed:
    age_expr = age_expression(config, columns)
    gender_expr = text_expression(columns, config.columns.gender)
    return sql.SQL(
        "WITH normalized AS ("
        "SELECT {age_expr} AS age_value, "
        "CASE "
        "WHEN LOWER({gender}) IN ('f', 'femme', 'female', 'vehivavy') "
        "THEN 'Femme' "
        "WHEN LOWER({gender}) IN ('h', 'm', 'homme', 'male', 'lehilahy') "
        "THEN 'Homme' "
        "ELSE 'Non renseigné / autre' END AS gender_group "
        "FROM {table}), grouped AS ("
        "SELECT gender_group, "
        "CASE "
        "WHEN age_value BETWEEN 0 AND 17 THEN '<18' "
        "WHEN age_value BETWEEN 18 AND 24 THEN '18–24' "
        "WHEN age_value BETWEEN 25 AND 34 THEN '25–34' "
        "WHEN age_value BETWEEN 35 AND 44 THEN '35–44' "
        "WHEN age_value BETWEEN 45 AND 54 THEN '45–54' "
        "WHEN age_value BETWEEN 55 AND 64 THEN '55–64' "
        "WHEN age_value >= 65 THEN '65+' "
        "ELSE 'Non renseigné' END AS age_group "
        "FROM normalized) "
        "SELECT gender_group, age_group, COUNT(*)::bigint AS registrations "
        "FROM grouped GROUP BY gender_group, age_group "
        "HAVING COUNT(*) >= {k_min} "
        "ORDER BY gender_group, age_group"
    ).format(
        age_expr=age_expr,
        gender=gender_expr,
        table=table_identifier(qualified_table),
        k_min=sql.Literal(K_MIN),
    )


def build_geography_query(
    config: ProjectConfig, qualified_table: str, columns: dict[str, str]
) -> sql.Composed:
    district_expr = text_expression(columns, config.columns.district)
    commune_expr = text_expression(columns, config.columns.commune)
    return sql.SQL(
        "WITH source AS (SELECT "
        "COALESCE({district}, 'Non renseigné') AS district, "
        "COALESCE({commune}, 'Non renseigné') AS commune FROM {table}) "
        "SELECT district, commune, COUNT(*)::bigint AS registrations FROM source "
        "GROUP BY 1, 2 HAVING COUNT(*) >= {k_min} "
        "ORDER BY district, commune"
    ).format(
        district=district_expr,
        commune=commune_expr,
        table=table_identifier(qualified_table),
        k_min=sql.Literal(K_MIN),
    )


def build_activity_query(
    config: ProjectConfig, qualified_table: str, columns: dict[str, str]
) -> sql.Composed:
    activity = text_expression(columns, config.columns.activity)
    return sql.SQL(
        "WITH source AS (SELECT COALESCE({activity}, 'Non renseigné') AS activity "
        "FROM {table}) SELECT activity, COUNT(*)::bigint AS registrations "
        "FROM source GROUP BY 1 HAVING COUNT(*) >= {k_min} "
        "ORDER BY registrations DESC, activity"
    ).format(
        activity=activity,
        table=table_identifier(qualified_table),
        k_min=sql.Literal(K_MIN),
    )


def build_quality_query(
    config: ProjectConfig, qualified_table: str, columns: dict[str, str]
) -> sql.Composed:
    fields = config.columns
    registration_date = date_expression(columns, fields.registration_date)
    identifier = text_expression(columns, fields.identifier)
    gender = text_expression(columns, fields.gender)
    age = age_expression(config, columns)
    hh_size = numeric_expression(columns, fields.household_size)
    female_total = numeric_expression(columns, fields.female_total)
    male_total = numeric_expression(columns, fields.male_total)
    district = text_expression(columns, fields.district)
    commune = text_expression(columns, fields.commune)
    activity = text_expression(columns, fields.activity)
    return sql.SQL(
        "WITH base AS (SELECT {registration_date} AS registration_date, "
        "{identifier} AS identifier, {gender} AS gender_value, {age} AS age_value, "
        "{hh_size} AS hh_size, {female_total} AS female_total, "
        "{male_total} AS male_total, {district} AS district, {commune} AS commune, "
        "{activity} AS activity FROM {table}), "
        "stats AS (SELECT COUNT(*)::numeric AS total, "
        "COUNT(*) FILTER (WHERE registration_date IS NULL)::bigint AS missing_date, "
        "COUNT(*) FILTER (WHERE identifier IS NULL)::bigint AS missing_identifier, "
        "COUNT(*) FILTER (WHERE gender_value IS NULL)::bigint AS missing_gender, "
        "COUNT(*) FILTER (WHERE age_value IS NULL OR age_value < 0 OR age_value > 120)"
        "::bigint AS missing_age, "
        "COUNT(*) FILTER (WHERE hh_size IS NULL OR hh_size <= 0)::bigint AS bad_hh, "
        "COUNT(*) FILTER (WHERE hh_size IS NOT NULL AND female_total IS NOT NULL "
        "AND male_total IS NOT NULL AND hh_size <> female_total + male_total)"
        "::bigint AS inconsistent_hh, "
        "COUNT(*) FILTER (WHERE district IS NULL)::bigint AS missing_district, "
        "COUNT(*) FILTER (WHERE commune IS NULL)::bigint AS missing_commune, "
        "COUNT(*) FILTER (WHERE activity IS NULL)::bigint AS missing_activity "
        "FROM base), duplicates AS (SELECT COALESCE(SUM(n - 1), 0)::bigint AS issues "
        "FROM (SELECT COUNT(*) AS n FROM base WHERE identifier IS NOT NULL "
        "GROUP BY identifier HAVING COUNT(*) > 1) d), metrics AS ("
        "SELECT 1 AS metric_order, 'Date d''enregistrement manquante'::text AS "
        "metric_label, missing_date AS issues FROM stats UNION ALL "
        "SELECT 2, 'Identifiant manquant', missing_identifier FROM stats UNION ALL "
        "SELECT 3, 'Identifiants dupliqués', issues FROM duplicates UNION ALL "
        "SELECT 4, 'Sexe du bénéficiaire manquant', missing_gender FROM stats UNION ALL "
        "SELECT 5, 'Âge du bénéficiaire manquant ou invalide', missing_age FROM stats "
        "UNION ALL SELECT 6, 'Taille du ménage manquante ou invalide', bad_hh FROM stats "
        "UNION ALL SELECT 7, 'Taille différente du total femmes + hommes', "
        "inconsistent_hh FROM stats UNION ALL "
        "SELECT 8, 'District manquant', missing_district FROM stats UNION ALL "
        "SELECT 9, 'Commune manquante', missing_commune FROM stats UNION ALL "
        "SELECT 10, 'Activité principale manquante', missing_activity FROM stats) "
        "SELECT metric_label, "
        "CASE WHEN issues BETWEEN 1 AND {small_max} THEN NULL ELSE issues END "
        "AS issue_count, CASE WHEN issues BETWEEN 1 AND {small_max} THEN NULL "
        "ELSE ROUND(100.0 * issues / NULLIF(total, 0), 2) END AS issue_rate_pct, "
        "(issues BETWEEN 1 AND {small_max}) AS suppressed_small_cell "
        "FROM metrics CROSS JOIN stats ORDER BY metric_order"
    ).format(
        registration_date=registration_date,
        identifier=identifier,
        gender=gender,
        age=age,
        hh_size=hh_size,
        female_total=female_total,
        male_total=male_total,
        district=district,
        commune=commune,
        activity=activity,
        table=table_identifier(qualified_table),
        small_max=sql.Literal(K_MIN - 1),
    )


def build_query(
    name: str,
    config: ProjectConfig,
    qualified_table: str,
    columns: dict[str, str],
) -> sql.Composed:
    builders = {
        "kpis": build_kpi_query,
        "trend": build_trend_query,
        "demography": build_demography_query,
        "geography": build_geography_query,
        "activity": build_activity_query,
        "quality": build_quality_query,
    }
    return builders[name](config, qualified_table, columns)


@st.cache_data(ttl=300, show_spinner=False)
def load_summary(
    project_code: str,
    name: str,
    _url: str,
    qualified_table: str,
) -> pd.DataFrame:
    """Load one controlled aggregate directly from the selected project table."""
    if name not in EXPECTED_COLUMNS:
        raise ValueError("Résumé non autorisé")
    config = next(item for item in PROJECTS.values() if item.code == project_code)

    with psycopg.connect(
        _url,
        autocommit=True,
        row_factory=dict_row,
        connect_timeout=10,
    ) as conn:
        conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        conn.execute("SET statement_timeout = '15s'")
        columns = table_columns(conn, qualified_table)
        validate_project_columns(config, columns)
        rows = conn.execute(build_query(name, config, qualified_table, columns)).fetchall()

    frame = pd.DataFrame(rows)
    if frame.empty:
        return empty_result(name)
    return frame.reindex(columns=EXPECTED_COLUMNS[name])


def safe_load(
    name: str,
    config: ProjectConfig,
    url: str,
    qualified_table: str,
) -> pd.DataFrame:
    try:
        return load_summary(config.code, name, url, qualified_table)
    except InvalidTableName as exc:
        st.error(str(exc))
        st.stop()
    except ConfiguredTableMissing:
        LOGGER.exception("Table configurée absente : %s", qualified_table)
        st.error(
            f"La table configurée pour {config.label} est absente ou inaccessible : "
            f"{qualified_table}. Vérifiez {config.table_secret}."
        )
        st.stop()
    except SchemaMismatch as exc:
        LOGGER.exception("Schéma inattendu pour %s", config.label)
        st.error(str(exc))
        st.stop()
    except psycopg.errors.UndefinedTable:
        LOGGER.exception("Table SQL absente : %s", name)
        st.error(
            f"La table SQL nécessaire est absente dans la base de {config.label}."
        )
        st.stop()
    except psycopg.errors.UndefinedColumn:
        LOGGER.exception("Colonne SQL absente : %s", name)
        st.error(
            f"Une colonne configurée est absente de {qualified_table}. "
            "Vérifiez la section PROJECTS dans app.py."
        )
        st.stop()
    except psycopg.errors.InsufficientPrivilege:
        LOGGER.exception("Permission SQL insuffisante : %s", name)
        st.error(
            "Le rôle de lecture ne dispose pas des permissions SELECT nécessaires "
            f"pour {config.label}."
        )
        st.stop()
    except psycopg.OperationalError:
        LOGGER.exception("Échec de connexion à Neon pour %s", config.label)
        st.error(
            f"Connexion à Neon impossible pour {config.label}. Vérifiez "
            f"{config.database_secret} dans les Secrets de Streamlit."
        )
        st.stop()
    except Exception:
        LOGGER.exception("Échec du chargement du résumé %s pour %s", name, config.label)
        st.error(
            f"Impossible de charger les agrégats de {config.label}. Vérifiez la "
            "structure de la table et les permissions du rôle de lecture."
        )
        st.stop()


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------


def number(value: object, decimals: int = 0) -> str:
    if value is None or pd.isna(value):
        return "—"
    return f"{float(value):,.{decimals}f}".replace(",", " ").replace(".", ",")


def percent(value: object, decimals: int = 1) -> str:
    formatted = number(value, decimals)
    return "—" if formatted == "—" else f"{formatted} %"


def apply_fao_chart_layout(fig, *, show_legend: bool = True) -> None:
    fig.update_layout(
        paper_bgcolor="#FFFFFF",
        plot_bgcolor="#FFFFFF",
        font={"family": "Arial, sans-serif", "color": FAO_DARK_GRAY, "size": 13},
        margin={"l": 12, "r": 55, "t": 35, "b": 12},
        showlegend=show_legend,
        legend={
            "title": {"font": {"color": FAO_LEGEND_BLUE, "size": 12}},
            "font": {"color": FAO_LEGEND_BLUE, "size": 12},
            "bgcolor": "rgba(229,236,244,0.65)",
            "bordercolor": FAO_LIGHT_BLUE,
            "borderwidth": 1,
        },
        hoverlabel={
            "bgcolor": "#FFFFFF",
            "bordercolor": FAO_BLUE,
            "font": {"color": FAO_DARK_GRAY},
        },
    )
    fig.update_xaxes(
        showgrid=True,
        gridcolor=FAO_LIGHT_GRAY,
        zeroline=False,
        linecolor=FAO_LIGHT_BLUE,
        tickfont={"color": FAO_DARK_GRAY},
        title_font={"color": FAO_LEGEND_BLUE},
    )
    fig.update_yaxes(
        showgrid=True,
        gridcolor=FAO_LIGHT_GRAY,
        zeroline=False,
        linecolor=FAO_LIGHT_BLUE,
        tickfont={"color": FAO_DARK_GRAY},
        title_font={"color": FAO_LEGEND_BLUE},
    )


def kpi_card(container, label: str, value: str, accent: str = FAO_BLUE) -> None:
    container.markdown(
        f"""
        <div class="fao-kpi" style="--kpi-accent:{escape(accent)};">
          <div class="fao-kpi-label">{escape(label)}</div>
          <div class="fao-kpi-value">{escape(value)}</div>
          <div class="fao-kpi-rule"></div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def aggregate_download(
    df: pd.DataFrame,
    label: str,
    filename: str,
) -> None:
    if df.empty:
        return
    st.download_button(
        label,
        data=df.to_csv(index=False).encode("utf-8-sig"),
        file_name=filename,
        mime="text/csv",
        help="Le téléchargement contient uniquement les agrégats affichés.",
    )


# -----------------------------------------------------------------------------
# FAO theme
# -----------------------------------------------------------------------------

st.markdown(
    f"""
    <style>
      :root {{
        --fao-blue: {FAO_BLUE};
        --fao-light-blue: {FAO_LIGHT_BLUE};
        --fao-dark-gray: {FAO_DARK_GRAY};
        --fao-light-gray: {FAO_LIGHT_GRAY};
        --fao-orange: {FAO_ORANGE};
        --fao-legend-blue: {FAO_LEGEND_BLUE};
      }}
      .stApp {{ color: var(--fao-dark-gray); }}
      [data-testid="stHeader"] {{
        background: rgba(255,255,255,.96);
        border-bottom: 1px solid var(--fao-light-blue);
      }}
      [data-testid="stSidebar"] {{
        background: linear-gradient(180deg,#FFFFFF 0%,var(--fao-light-blue) 100%);
        border-right: 1px solid #CBD9E7;
      }}
      h1,h2,h3 {{ color: var(--fao-legend-blue); letter-spacing: -.015em; }}
      h1 {{
        border-bottom: 4px solid var(--fao-blue);
        padding-bottom: .55rem;
        margin-bottom: .65rem;
      }}
      .fao-kpi {{
        --kpi-accent: var(--fao-blue);
        position: relative;
        min-height: 138px;
        padding: 1.15rem 1.2rem 1rem;
        border: 1px solid #D5E0EB;
        border-top: 5px solid var(--kpi-accent);
        border-radius: 10px;
        background: linear-gradient(145deg,#FFFFFF 0%,var(--fao-light-blue) 125%);
        box-shadow: 0 5px 16px rgba(28,71,103,.10);
        overflow: hidden;
      }}
      .fao-kpi::after {{
        content: "";
        position: absolute;
        width: 70px;
        height: 70px;
        right: -24px;
        bottom: -28px;
        border-radius: 50%;
        background: var(--kpi-accent);
        opacity: .08;
      }}
      .fao-kpi-label {{
        min-height: 2.5rem;
        color: var(--fao-dark-gray);
        font-size: .82rem;
        font-weight: 700;
        line-height: 1.25;
        letter-spacing: .045em;
        text-transform: uppercase;
      }}
      .fao-kpi-value {{
        color: var(--fao-legend-blue);
        font-size: clamp(1.55rem,2.25vw,2.25rem);
        font-weight: 750;
        line-height: 1.15;
        margin-top: .35rem;
        white-space: nowrap;
      }}
      .fao-kpi-rule {{
        width: 42px;
        height: 3px;
        margin-top: .85rem;
        border-radius: 4px;
        background: var(--kpi-accent);
      }}
      .stButton > button,.stDownloadButton > button {{
        border: 1px solid var(--fao-blue);
        border-radius: 7px;
        color: #FFFFFF;
        background: var(--fao-blue);
        font-weight: 700;
      }}
      .stButton > button:hover,.stDownloadButton > button:hover {{
        border-color: var(--fao-orange);
        color: #FFFFFF;
        background: var(--fao-orange);
      }}
      [data-testid="stDataFrame"],[data-testid="stExpander"] {{
        border: 1px solid var(--fao-light-blue);
        border-radius: 8px;
        overflow: hidden;
      }}
    </style>
    """,
    unsafe_allow_html=True,
)


# -----------------------------------------------------------------------------
# App shell and project selection
# -----------------------------------------------------------------------------

with st.sidebar:
    st.header("Projet et source")
    selected_project = st.selectbox(
        "Projet",
        options=list(PROJECTS),
        index=0,
        help="Chaque projet utilise sa propre base Neon et sa propre table.",
    )

config = PROJECTS[selected_project]
url, qualified_table = project_connection(config)

try:
    split_table_name(qualified_table)
except InvalidTableName as exc:
    st.error(f"{config.table_secret} est invalide. {exc}")
    st.stop()

if not url:
    st.warning(
        f"Ajoutez {config.database_secret} dans les Secrets de Streamlit pour "
        f"ouvrir {config.label}."
    )
    st.stop()

st.title(f"TDB bénéficiaires - {config.label}")
st.caption(
    "Données issues directement de la base Neon sélectionnée, sous forme "
    "d'agrégats protégés. Aucun fichier Excel n'est téléversé."
)

with st.sidebar:
    st.caption(f"Table : {qualified_table}")
    with st.expander("Colonnes utilisées", expanded=False):
        st.markdown(
            "\n".join(
                [
                    f"- Date : `{config.columns.registration_date[0]}`",
                    f"- Identifiant : `{config.columns.identifier[0]}`",
                    "- Sexe : "
                    + " → ".join(f"`{name}`" for name in config.columns.gender),
                    "- Âge : "
                    + " → ".join(
                        f"`{name}`"
                        for name in (
                            config.columns.age + config.columns.birth_date
                        )
                    ),
                    f"- Taille du ménage : `{config.columns.household_size[0]}`",
                    f"- District : `{config.columns.district[0]}`",
                    f"- Commune : `{config.columns.commune[0]}`",
                    "- Activité : "
                    + " → ".join(f"`{name}`" for name in config.columns.activity),
                ]
            )
        )
    st.divider()
    st.header("Navigation")
    page = st.radio(
        "Section",
        [
            "Vue d'ensemble",
            "Données agrégées",
            "Qualité des données",
            "Protection des données",
        ],
        label_visibility="collapsed",
    )
    st.divider()
    st.info(
        f"Seuil de confidentialité : les groupes de moins de {K_MIN} "
        "enregistrements sont masqués."
    )
    if st.button("Actualiser les résumés", use_container_width=True):
        st.cache_data.clear()
        st.rerun()


# -----------------------------------------------------------------------------
# Page 1: Overview
# -----------------------------------------------------------------------------

if page == "Vue d'ensemble":
    kpis = safe_load("kpis", config, url, qualified_table)
    if kpis.empty:
        st.info("Aucun enregistrement agrégé disponible.")
        st.stop()

    row = kpis.iloc[0]
    c1, c2, c3, c4 = st.columns(4, gap="medium")
    kpi_card(c1, "Enregistrements", number(row.get("registrations")), FAO_BLUE)
    kpi_card(
        c2,
        "Personnes représentées",
        number(row.get("represented_people")),
        FAO_LEGEND_BLUE,
    )
    kpi_card(
        c3,
        "Taille moyenne du ménage",
        number(row.get("mean_hh_size"), 2),
        FAO_ORANGE,
    )
    kpi_card(
        c4,
        "Part de bénéficiaires femmes",
        percent(row.get("female_beneficiary_pct"), 1),
        FAO_BLUE,
    )

    st.subheader("Évolution journalière des enregistrements")
    trend = safe_load("trend", config, url, qualified_table)
    if trend.empty:
        st.info(
            "Aucune date exploitable n'est disponible, ou aucun jour n'atteint "
            f"le seuil minimal de {K_MIN} enregistrements."
        )
    else:
        trend["registration_date"] = pd.to_datetime(
            trend["registration_date"], errors="coerce"
        )
        trend = trend.dropna(subset=["registration_date"])
        fig = px.line(
            trend,
            x="registration_date",
            y="registrations",
            labels={
                "registration_date": "Date",
                "registrations": "Enregistrements",
            },
        )
        fig.update_traces(
            mode="lines+markers+text",
            line={"color": FAO_BLUE, "width": 4, "shape": "spline", "smoothing": 0.65},
            marker={
                "color": FAO_ORANGE,
                "size": 10,
                "line": {"color": "#FFFFFF", "width": 2},
            },
            text=trend["registrations"].astype(int).astype(str),
            textposition="top center",
            textfont={"color": FAO_LEGEND_BLUE, "size": 13},
            cliponaxis=False,
            hovertemplate=(
                "<b>%{x|%d/%m/%Y}</b><br>"
                "Enregistrements : %{y:,.0f}<extra></extra>"
            ),
        )
        fig.update_xaxes(title="Date d'enregistrement", tickformat="%d/%m/%Y")
        fig.update_yaxes(title="Nombre d'enregistrements", rangemode="tozero")
        apply_fao_chart_layout(fig, show_legend=False)
        st.plotly_chart(fig, use_container_width=True)

    st.subheader("Répartition par commune")
    geography = safe_load("geography", config, url, qualified_table)
    if geography.empty:
        st.info(
            "Les colonnes géographiques nécessaires ne sont pas disponibles, ou "
            "aucune commune ne respecte le seuil de confidentialité."
        )
    else:
        commune_data = (
            geography.groupby(["district", "commune"], as_index=False)["registrations"]
            .sum()
            .sort_values("registrations", ascending=True)
        )
        fig = px.bar(
            commune_data,
            x="registrations",
            y="commune",
            color="district",
            orientation="h",
            text="registrations",
            labels={
                "registrations": "Enregistrements",
                "commune": "Commune",
                "district": "District",
            },
            color_discrete_sequence=FAO_CHART_COLORS,
        )
        fig.update_traces(
            texttemplate="%{x:.0f}", textposition="outside", cliponaxis=False
        )
        apply_fao_chart_layout(fig)
        fig.update_layout(yaxis={"categoryorder": "total ascending"})
        st.plotly_chart(fig, use_container_width=True)


# -----------------------------------------------------------------------------
# Page 2: Aggregated data
# -----------------------------------------------------------------------------

elif page == "Données agrégées":
    st.subheader("Démographie agrégée")
    demography = safe_load("demography", config, url, qualified_table)
    if demography.empty:
        st.info(
            "Les champs d'âge et de sexe ne sont pas disponibles pour ce projet, "
            "ou aucune cellule démographique ne respecte le seuil de confidentialité."
        )
    else:
        d1, d2, d3 = st.columns(3, gap="medium")
        kpi_card(
            d1,
            "Enregistrements démographiques",
            number(demography["registrations"].sum()),
            FAO_BLUE,
        )
        kpi_card(
            d2,
            "Tranches d'âge publiables",
            number(demography["age_group"].nunique()),
            FAO_LEGEND_BLUE,
        )
        kpi_card(
            d3,
            "Groupes de sexe publiables",
            number(demography["gender_group"].nunique()),
            FAO_ORANGE,
        )
        fig = px.bar(
            demography,
            x="age_group",
            y="registrations",
            color="gender_group",
            barmode="group",
            text="registrations",
            labels={
                "age_group": "Tranche d'âge",
                "registrations": "Enregistrements",
                "gender_group": "Sexe",
            },
            color_discrete_map={
                "Femme": FAO_BLUE,
                "Homme": FAO_LEGEND_BLUE,
                "Non renseigné / autre": FAO_ORANGE,
            },
        )
        fig.update_traces(
            texttemplate="%{y:.0f}", textposition="outside", cliponaxis=False
        )
        apply_fao_chart_layout(fig)
        st.plotly_chart(fig, use_container_width=True)
        with st.expander("Voir le tableau démographique agrégé", expanded=True):
            st.dataframe(demography, use_container_width=True, hide_index=True)
        aggregate_download(
            demography,
            "Télécharger la démographie agrégée",
            f"demographie_agregee_{config.code}.csv",
        )

    st.subheader("Activités principales des ménages")
    activity = safe_load("activity", config, url, qualified_table)
    if activity.empty:
        st.info(
            "Le champ d'activité n'est pas disponible pour ce projet, ou aucun "
            "groupe d'activité ne respecte le seuil de confidentialité."
        )
    else:
        fig = px.bar(
            activity.sort_values("registrations", ascending=True),
            x="registrations",
            y="activity",
            orientation="h",
            text="registrations",
            labels={
                "registrations": "Enregistrements",
                "activity": "Activité principale",
            },
            color_discrete_sequence=[FAO_BLUE],
        )
        fig.update_traces(
            texttemplate="%{x:.0f}", textposition="outside", cliponaxis=False
        )
        apply_fao_chart_layout(fig, show_legend=False)
        fig.update_layout(yaxis={"categoryorder": "total ascending"})
        st.plotly_chart(fig, use_container_width=True)
        with st.expander("Voir le tableau des activités", expanded=True):
            st.dataframe(activity, use_container_width=True, hide_index=True)
        aggregate_download(
            activity,
            "Télécharger les activités agrégées",
            f"activites_agregees_{config.code}.csv",
        )


# -----------------------------------------------------------------------------
# Page 3: Data quality
# -----------------------------------------------------------------------------

elif page == "Qualité des données":
    st.subheader("Indicateurs de qualité agrégés")
    quality = safe_load("quality", config, url, qualified_table)
    if quality.empty:
        st.info("Aucun indicateur de qualité disponible pour les champs reconnus.")
    else:
        shown = quality.copy()
        suppression = shown["suppressed_small_cell"].fillna(False).astype(bool)
        counts = pd.to_numeric(shown["issue_count"], errors="coerce")
        rates = pd.to_numeric(shown["issue_rate_pct"], errors="coerce")

        q1, q2, q3 = st.columns(3, gap="medium")
        kpi_card(q1, "Contrôles exécutés", number(len(shown)), FAO_BLUE)
        kpi_card(
            q2,
            "Contrôles avec anomalies",
            number((counts.fillna(0) > 0).sum()),
            FAO_ORANGE,
        )
        kpi_card(
            q3,
            "Taux maximal visible",
            percent(rates.max(), 1),
            FAO_LEGEND_BLUE,
        )

        shown["issue_count_display"] = shown.apply(
            lambda row: (
                f"<{K_MIN}"
                if bool(row.get("suppressed_small_cell", False))
                else number(row.get("issue_count"))
            ),
            axis=1,
        )
        shown["issue_rate_display"] = shown.apply(
            lambda row: (
                "Masqué"
                if bool(row.get("suppressed_small_cell", False))
                else percent(row.get("issue_rate_pct"), 1)
            ),
            axis=1,
        )
        st.dataframe(
            shown[
                ["metric_label", "issue_count_display", "issue_rate_display"]
            ].rename(
                columns={
                    "metric_label": "Contrôle",
                    "issue_count_display": "Anomalies",
                    "issue_rate_display": "Taux",
                }
            ),
            use_container_width=True,
            hide_index=True,
        )

        chart_data = quality.loc[
            (~suppression) & (rates.fillna(0) > 0)
        ].dropna(subset=["issue_rate_pct"])
        if chart_data.empty:
            st.success(
                "Aucune anomalie visible pour les contrôles de qualité configurés."
            )
        else:
            fig = px.bar(
                chart_data.sort_values("issue_rate_pct", ascending=True),
                x="issue_rate_pct",
                y="metric_label",
                orientation="h",
                text="issue_rate_pct",
                labels={
                    "issue_rate_pct": "Taux d'anomalie (%)",
                    "metric_label": "Contrôle",
                },
                color_discrete_sequence=[FAO_ORANGE],
            )
            fig.update_traces(
                texttemplate="%{x:.1f}%", textposition="outside", cliponaxis=False
            )
            apply_fao_chart_layout(fig, show_legend=False)
            st.plotly_chart(fig, use_container_width=True)

        exportable = quality.loc[~suppression].copy()
        aggregate_download(
            exportable,
            "Télécharger les indicateurs publiables",
            f"qualite_agregee_{config.code}.csv",
        )


# -----------------------------------------------------------------------------
# Page 4: Data protection
# -----------------------------------------------------------------------------

else:
    st.subheader("Protection et confidentialité des données")
    st.markdown(
        f"""
Cette application présente uniquement des **informations agrégées** issues de la
base Neon du **{config.label}**.

**Deux sources séparées** : le filtre « Projet » choisit soit `DB_BENEF124` et
`TABLE_BENEF124`, soit `DB_BENEF138CHA` et `TABLE_BENEF138CHA`.

**Aucun upload Excel** : aucun classeur n'est demandé, téléversé ou lu par
l'application.

**Protection des petites cellules** : les groupes contenant moins de **{K_MIN}
enregistrements** ne sont pas affichés afin de réduire le risque
d'identification indirecte.

**Données personnelles exclues** : les noms, numéros de téléphone, CIN,
photographies, données biométriques, identifiants individuels et coordonnées GPS
ne sont jamais retournés par les requêtes de l'application.

**Accès limité à la base de données** : l'application ouvre une session en
lecture seule et exécute uniquement des agrégations contrôlées sur la table du
projet sélectionné.

**Exports limités** : seuls les résultats agrégés autorisés peuvent être
téléchargés.

**Secrets protégés** : les chaînes de connexion sont stockées dans les Secrets
de Streamlit ou dans des variables d'environnement et ne sont jamais affichées.
        """
    )
    st.info(
        "Les mesures appliquées réduisent le risque d'exposition des données "
        "personnelles. Les résultats doivent néanmoins être interprétés et partagés "
        "conformément aux règles applicables de protection et de gouvernance."
    )
