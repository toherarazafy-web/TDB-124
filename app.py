from __future__ import annotations

import logging
import os
from html import escape
from typing import Final

import pandas as pd
import plotly.express as px
import psycopg
import streamlit as st
from psycopg.rows import dict_row


# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------
st.set_page_config(
    page_title="TDB bénéficiaires - Projet 124",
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

ALLOWED_QUERIES: Final[dict[str, str]] = {
    "kpis": "SELECT * FROM analytics.v_dashboard_kpis",
    "trend": (
        "SELECT * FROM analytics.v_registration_daily "
        "ORDER BY registration_date"
    ),
    "demography": (
        "SELECT * FROM analytics.v_demography "
        "ORDER BY gender_group, age_group"
    ),
    "geography": (
        "SELECT * FROM analytics.v_geography "
        "ORDER BY district, commune"
    ),
    "activity": (
        "SELECT * FROM analytics.v_household_activity "
        "ORDER BY registrations DESC, activity"
    ),
    "quality": """
    SELECT
        metric_label,
        issue_count,
        issue_rate_pct,
        suppressed_small_cell
    FROM analytics.v_quality
    WHERE LOWER(metric_label) NOT LIKE '%subvention%'
      AND LOWER(metric_label) NOT LIKE '%coupon%'
      AND LOWER(metric_label) NOT LIKE '%voucher%'
    ORDER BY metric_label
""",
}


# -----------------------------------------------------------------------------
# Data access
# -----------------------------------------------------------------------------
def database_url() -> str | None:
    """Read the restricted Neon connection without displaying it."""
    try:
        value = st.secrets.get("DB_BENEF124")
        if value:
            return str(value)
    except Exception:
        pass
    return os.getenv("DB_BENEF124")


@st.cache_data(ttl=300, show_spinner=False)
def load_summary(name: str, _url: str) -> pd.DataFrame:
    """Run only a fixed, allow-listed aggregate query."""
    if name not in ALLOWED_QUERIES:
        raise ValueError("Résumé non autorisé")

    with psycopg.connect(
        _url,
        autocommit=True,
        row_factory=dict_row,
        connect_timeout=10,
    ) as conn:
        conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        conn.execute("SET statement_timeout = '15s'")
        rows = conn.execute(ALLOWED_QUERIES[name]).fetchall()

    return pd.DataFrame(rows)


def safe_load(name: str, url: str) -> pd.DataFrame:
    try:
        return load_summary(name, url)
    except psycopg.errors.UndefinedTable:
        LOGGER.exception("Vue SQL absente : %s", name)
        st.error(
            "Une vue SQL nécessaire est absente dans le schéma analytics de Neon."
        )
        st.stop()
    except psycopg.errors.InsufficientPrivilege:
        LOGGER.exception("Permission SQL insuffisante : %s", name)
        st.error(
            "Le rôle dashboard_reader ne dispose pas des permissions SELECT "
            "nécessaires sur les vues analytics."
        )
        st.stop()
    except psycopg.OperationalError:
        LOGGER.exception("Échec de connexion à Neon")
        st.error(
            "Connexion à Neon impossible. Vérifiez DB_BENEF124 dans les Secrets "
            "de Streamlit, ainsi que l'utilisateur, le mot de passe, l'hôte et la base 124."
        )
        st.stop()
    except Exception:
        LOGGER.exception("Échec du chargement du résumé %s", name)
        st.error(
            "Impossible de charger les résultats agrégés. Vérifiez la structure des "
            "vues analytics et les permissions du rôle dashboard_reader."
        )
        st.stop()


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------
def number(value: object, decimals: int = 0) -> str:
    if value is None or pd.isna(value):
        return "—"
    return f"{float(value):,.{decimals}f}".replace(",", " ").replace(".", ",")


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


def aggregate_download(df: pd.DataFrame, label: str, filename: str) -> None:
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
# App shell
# -----------------------------------------------------------------------------
st.title("TDB bénéficiaires - projet 124")
st.caption(
    "Tableau de bord fondé uniquement sur des vues SQL agrégées et protégées."
)

url = database_url()
if not url:
    st.warning("Ajoutez DB_BENEF124 dans les Secrets de Streamlit.")
    st.stop()

with st.sidebar:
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
    kpis = safe_load("kpis", url)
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
        f"{number(row.get('female_beneficiary_pct'), 1)} %",
        FAO_BLUE,
    )

    st.subheader("Évolution journalière des enregistrements")
    trend = safe_load("trend", url)
    if trend.empty:
        st.info(f"Aucun jour n'atteint le seuil minimal de {K_MIN} enregistrements.")
    else:
        trend["registration_date"] = pd.to_datetime(trend["registration_date"])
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
            line={"color": FAO_BLUE, "width": 4, "shape": "spline", "smoothing": .65},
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
        fig.update_xaxes(
            title="Date d'enregistrement",
            tickformat="%d/%m/%Y",
            dtick="D1",
        )
        fig.update_yaxes(
            title="Nombre d'enregistrements",
            rangemode="tozero",
            dtick=5,
        )
        apply_fao_chart_layout(fig, show_legend=False)
        st.plotly_chart(fig, use_container_width=True)

    st.subheader("Répartition par commune")
    geography = safe_load("geography", url)
    if geography.empty:
        st.info("Aucune commune ne respecte le seuil de confidentialité.")
    elif "commune" not in geography.columns:
        st.error(
            "La vue analytics.v_geography doit contenir les colonnes district, "
            "commune et registrations."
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
            texttemplate="%{x:.0f}",
            textposition="outside",
            cliponaxis=False,
        )
        apply_fao_chart_layout(fig)
        fig.update_layout(yaxis={"categoryorder": "total ascending"})
        st.plotly_chart(fig, use_container_width=True)


# -----------------------------------------------------------------------------
# Page 2: Aggregated data
# -----------------------------------------------------------------------------
elif page == "Données agrégées":
    st.subheader("Démographie agrégée")
    demography = safe_load("demography", url)

    if demography.empty:
        st.info("Aucune cellule démographique ne respecte le seuil de confidentialité.")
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
            texttemplate="%{y:.0f}",
            textposition="outside",
            cliponaxis=False,
        )
        apply_fao_chart_layout(fig)
        st.plotly_chart(fig, use_container_width=True)

        with st.expander("Voir le tableau démographique agrégé", expanded=True):
            st.dataframe(demography, use_container_width=True, hide_index=True)
            aggregate_download(
                demography,
                "Télécharger la démographie agrégée",
                "demographie_agregee.csv",
            )

    st.subheader("Activités principales des ménages")
    activity = safe_load("activity", url)

    if activity.empty:
        st.info("Aucun groupe d'activité ne respecte le seuil de confidentialité.")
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
            texttemplate="%{x:.0f}",
            textposition="outside",
            cliponaxis=False,
        )
        apply_fao_chart_layout(fig, show_legend=False)
        fig.update_layout(yaxis={"categoryorder": "total ascending"})
        st.plotly_chart(fig, use_container_width=True)

        with st.expander("Voir le tableau des activités", expanded=True):
            st.dataframe(activity, use_container_width=True, hide_index=True)
            aggregate_download(
                activity,
                "Télécharger les activités agrégées",
                "activites_agregees.csv",
            )


# -----------------------------------------------------------------------------
# Page 3: Data quality
# -----------------------------------------------------------------------------
elif page == "Qualité des données":
    st.subheader("Indicateurs de qualité agrégés")
    quality = safe_load("quality", url)

    if quality.empty:
        st.info("Aucun indicateur de qualité disponible.")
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
            f"{number(rates.max(), 1)} %",
            FAO_LEGEND_BLUE,
        )

        shown["issue_count_display"] = shown.apply(
            lambda r: (
                f"<{K_MIN}"
                if bool(r.get("suppressed_small_cell", False))
                else number(r.get("issue_count"))
            ),
            axis=1,
        )
        shown["issue_rate_display"] = shown.apply(
            lambda r: (
                "Masqué"
                if bool(r.get("suppressed_small_cell", False))
                else f"{number(r.get('issue_rate_pct'), 1)} %"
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
                "Aucune anomalie visible pour les contrôles de qualité actuellement configurés."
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
                texttemplate="%{x:.1f}%",
                textposition="outside",
                cliponaxis=False,
            )
            apply_fao_chart_layout(fig, show_legend=False)
            st.plotly_chart(fig, use_container_width=True)

        exportable = quality.loc[~suppression].copy()
        aggregate_download(
            exportable,
            "Télécharger les indicateurs publiables",
            "qualite_agregee.csv",
        )


# -----------------------------------------------------------------------------
# Page 4: Data protection
# -----------------------------------------------------------------------------
else:
    st.subheader("Protection et confidentialité des données")
    st.markdown(
        """
Cette application a été conçue pour présenter uniquement des **informations agrégées** tout en limitant l'exposition des données individuelles.

- **Données agrégées uniquement** : le tableau de bord présente des indicateurs, totaux, répartitions et tendances plutôt que des enregistrements individuels.

- **Protection des petites cellules** : les groupes contenant moins de **5 enregistrements** ne sont pas affichés afin de réduire le risque d'identification indirecte.

- **Données personnelles exclues** : les noms, numéros de téléphone, CIN, photographies, données biométriques, identifiants individuels et coordonnées GPS ne sont pas chargés dans l'application.

- **Accès limité à la base de données** : l'application utilise un compte dédié en lecture seule ayant accès uniquement aux résultats agrégés nécessaires.

- **Requêtes contrôlées** : l'application exécute uniquement des requêtes prédéfinies. Les utilisateurs ne peuvent pas soumettre librement des requêtes à la base de données.

- **Exports limités** : seuls les résultats agrégés autorisés peuvent être téléchargés.

- **Secrets protégés** : les informations de connexion sont stockées dans les Secrets de Streamlit et ne sont pas intégrées au code publié sur GitHub.
        """
    )
    st.info(
        "Les mesures appliquées réduisent le risque d'exposition des données personnelles. "
        "Les résultats doivent néanmoins être interprétés et partagés conformément aux "
        "règles applicables de protection et de gouvernance des données."
    )
