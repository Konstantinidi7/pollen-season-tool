#!/usr/bin/env python
# coding: utf-8

# In[ ]:





# In[1]:


import warnings
import os
from pathlib import Path

import pandas as pd
import dash
from dash import Dash, dcc, html, Input, Output, State
import plotly.graph_objects as go

from sqlalchemy import create_engine, text

# ----- suppress openpyxl header/footer warning -----
warnings.filterwarnings(
    "ignore",
    category=UserWarning,
    module="openpyxl.worksheet.header_footer"
)

# ================== PATHS ==================

BASE_DIR = Path(__file__).resolve().parent
data_dir = BASE_DIR / "data"

# файлы должны лежать в папке data рядом с app.py
pollen_path = data_dir / '1995-2024 al_co_be_po_qu.xlsx'
weather_path = data_dir / '1994-2014 ср сут МОМГУ тра влть осадки.xlsx'

# ================== DB SETUP ==================

# если DATABASE_URL задан (на Render) → подключаемся к Postgres
# если нет → локально создаём seasons.db (SQLite)
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    f"sqlite:///{BASE_DIR / 'seasons.db'}"
)

engine = create_engine(DATABASE_URL, future=True)


def init_db():
    """Создаём таблицу seasons, если её ещё нет."""
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS seasons (
                species    TEXT    NOT NULL,
                year       INTEGER NOT NULL,
                start_date DATE    NOT NULL,
                end_date   DATE    NOT NULL,
                PRIMARY KEY (species, year)
            )
        """))


def species_code(species_name: str) -> str:
    """Take only species code (first word), e.g. 'ALNU ольха' -> 'ALNU'."""
    return species_name.split()[0] if species_name else ""


def db_load_season_bounds(species_name: str, year: int):
    """
    Считать (start_date, end_date) для вида/года из БД.
    Если ещё не размечено — вернуть (None, None).
    """
    sp = species_code(species_name)
    with engine.begin() as conn:
        row = conn.execute(
            text("""
                SELECT start_date, end_date
                FROM seasons
                WHERE species = :s AND year = :y
            """),
            {"s": sp, "y": int(year)}
        ).mappings().first()

    if row:
        # приводим к pandas.Timestamp, чтобы совпадало с sub['Дата']
        start = pd.to_datetime(row["start_date"])
        end = pd.to_datetime(row["end_date"])
        return start, end
    return None, None


def db_save_season_bounds(species_name: str, year: int,
                          start_date, end_date):
    """
    Записать/обновить сезон в БД.
    Работает и для Postgres, и для SQLite.
    """
    if start_date > end_date:
        start_date, end_date = end_date, start_date

    sp = species_code(species_name)

    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO seasons (species, year, start_date, end_date)
                VALUES (:s, :y, :start, :end)
                ON CONFLICT (species, year) DO UPDATE
                SET start_date = EXCLUDED.start_date,
                    end_date   = EXCLUDED.end_date
            """),
            {
                "s": sp,
                "y": int(year),
                "start": start_date.date(),
                "end": end_date.date(),
            }
        )

# ================== LOAD & PREPARE DATA ==================

pollen = pd.read_excel(pollen_path)
weather = pd.read_excel(weather_path)

# rename first column to "Дата"
pollen.rename(columns={pollen.columns[0]: 'Дата'}, inplace=True)
weather.rename(columns={weather.columns[0]: 'Дата'}, inplace=True)

# dates to datetime
pollen['Дата'] = pd.to_datetime(pollen['Дата'], dayfirst=True)
weather['Дата'] = pd.to_datetime(weather['Дата'], dayfirst=True)

# weather columns
weather.columns = ['Дата', 'Осадки', 'Ср. Т воздуха', 'Ср.Влажность']

# pollen species (column names in the Excel file!)
species = ['ALNU ольха', 'BETU береза', 'CORY орешник', 'POAC злаки', 'QUER дуб']

# numeric pollen values, keep NaN as NaN
pollen[species] = pollen[species].apply(pd.to_numeric, errors='coerce')

# cut weather range & merge
weather = weather[weather['Дата'] >= pollen['Дата'].min()]
df = pd.merge(pollen, weather, on='Дата', how='inner')

# add year column
df['Год'] = df['Дата'].dt.year
all_years = sorted(df['Год'].unique().tolist())

# ================== HELPER FUNCTIONS ==================

def get_year_window(species_name, year):
    """
    For a given species/year:
    - take all days of this year,
    - find first day with pollen > 0 and last day with pollen > 0,
    - add 2-day margin on both sides,
    - return full segment between them (including zeros and NaNs inside).

    If there are no positive values at all, returns the whole year.
    """
    year_data = df[df['Год'] == year].sort_values('Дата').copy()
    if year_data.empty:
        return year_data.reset_index(drop=True)

    vals = year_data[species_name]
    positive_mask = vals.notna() & (vals > 0)

    if not positive_mask.any():
        # no positive pollen at all → show full year
        return year_data.reset_index(drop=True)

    pos_dates = year_data.loc[positive_mask, 'Дата']
    start_date = pos_dates.min()
    end_date = pos_dates.max()

    # add 2 days margin on both sides
    start_date = start_date - pd.Timedelta(days=2)
    end_date = end_date + pd.Timedelta(days=2)

    # clip to available dates in this year
    min_date = year_data['Дата'].min()
    max_date = year_data['Дата'].max()
    if start_date < min_date:
        start_date = min_date
    if end_date > max_date:
        end_date = max_date

    mask = (year_data['Дата'] >= start_date) & (year_data['Дата'] <= end_date)
    sub = year_data[mask].copy().reset_index(drop=True)
    return sub


def make_figure(species_name, year, start_idx, end_idx):
    """
    Plot pollen curve for species/year and highlight season between
    start_idx and end_idx inside the [first>0-2d ; last>0+2d] window.
    """
    sub = get_year_window(species_name, year)
    if sub.empty:
        return go.Figure(), None, None

    n = len(sub)
    start_idx = max(0, min(start_idx, n - 1))
    end_idx = max(0, min(end_idx, n - 1))
    i0, i1 = sorted((start_idx, end_idx))

    start_date = sub.loc[i0, 'Дата']
    end_date = sub.loc[i1, 'Дата']

    vals = sub[species_name]

    # colors + sizes: zeros grey & smaller, nonzeros orange & larger
    marker_colors = []
    marker_sizes = []
    for v in vals:
        if pd.notna(v) and v == 0:
            marker_colors.append('lightgray')  # zero
            marker_sizes.append(4)             # smaller
        else:
            marker_colors.append('orange')     # >0 or NaN
            marker_sizes.append(7)             # larger

    fig = go.Figure()

    fig.add_trace(go.Scatter(
        x=sub['Дата'],
        y=sub[species_name],
        mode='lines+markers',
        name=species_name,
        line=dict(color='orange', width=2),
        marker=dict(size=marker_sizes, color=marker_colors),
        hovertemplate='pollen: %{y}<extra></extra>',
        connectgaps=False
    ))

    fig.add_vrect(
        x0=start_date,
        x1=end_date,
        fillcolor='rgba(255,230,150,0.4)',
        line_width=0,
        layer='below',
    )

    fig.add_vline(
        x=start_date,
        line_width=2,
        line_color='green',
        name='Season start',
    )

    fig.add_vline(
        x=end_date,
        line_width=2,
        line_color='red',
        name='Season end',
    )

    fig.update_layout(
        title=f'{species_name} — {year}',
        xaxis_title='Date',
        yaxis_title='Pollen',
        margin=dict(l=40, r=20, t=60, b=40),
        hovermode='x unified',
        hoverlabel=dict(bgcolor='rgba(255,255,255,0.5)'),
        width=1300,
        font=dict(size=14)
    )

    fig.update_xaxes(
        nticks=8,
        range=[sub['Дата'].iloc[0], sub['Дата'].iloc[-1]]
    )

    return fig, start_date, end_date

# ================== DASH APP ==================

app = Dash(__name__)
server = app.server  # для gunicorn/Render

# создаём таблицу seasons
init_db()

app.layout = html.Div(
    style={'font-family': 'Arial', 'padding': '20px'},
    children=[
        dcc.Store(id='season-indices-store'),

        html.H2("Seasons"),

        html.Div(
            style={'display': 'flex', 'gap': '30px', 'flexWrap': 'wrap'},
            children=[
                html.Div([
                    html.Label("Pollen type:"),
                    dcc.Dropdown(
                        id='species-dropdown',
                        options=[{'label': s, 'value': s} for s in species],
                        value=species[0],
                        clearable=False,
                        style={'width': '250px'}
                    ),
                ]),
                html.Div([
                    html.Label("Year:"),
                    dcc.Dropdown(
                        id='year-dropdown',
                        options=[{'label': int(y), 'value': int(y)} for y in all_years],
                        value=int(all_years[0]),
                        clearable=False,
                        style={'width': '150px'}
                    ),
                ]),
            ]
        ),

        html.Br(),
        dcc.Graph(id='pollen-graph'),

        # ===== ОДНА ГОРИЗОНТАЛЬ: слева Mark+Save, по центру Prev/Next =====
        html.Div(
            style={
                'marginTop': '20px',
                'position': 'relative',
                'minHeight': '80px'
            },
            children=[
                # ЛЕВЫЙ блок
                html.Div(
                    style={
                        'display': 'flex',
                        'flexDirection': 'column',
                        'alignItems': 'flex-start'
                    },
                    children=[
                        html.Div([
                            html.Label("", style={'fontSize': '16px'}),
                            dcc.RadioItems(
                                id='which-boundary',
                                options=[
                                    {'label': 'start', 'value': 'start'},
                                    {'label': 'end', 'value': 'end'},
                                ],
                                value='start',
                                inline=True,
                                style={'marginTop': '5px', 'fontSize': '16px'}
                            )
                        ]),
                        html.Div(
                            id='season-text',
                            style={'fontSize': 18, 'padding': '10px 0'}
                        ),
                        html.Button(
                            "Save season",
                            id='save-button',
                            n_clicks=0,
                            style={
                                'fontSize': '16px',
                                'padding': '6px 20px'
                            }
                        ),
                        html.Span(
                            id='save-output',
                            style={'marginLeft': '15px', 'fontSize': 14, 'color': 'green'}
                        ),
                    ]
                ),

                # ЦЕНТР: Prev / Next
                html.Div(
                    style={
                        'position': 'absolute',
                        'left': '50%',
                        'top': '0',
                        'transform': 'translateX(-50%)',
                        'display': 'flex',
                        'gap': '20px',
                        'alignItems': 'center',
                    },
                    children=[
                        html.Button(
                            "⟵ Previous",
                            id='prev-year-button',
                            n_clicks=0,
                            style={
                                'fontSize': '15px',
                                'padding': '5px 18px'
                            }
                        ),
                        html.Button(
                            "Next ⟶",
                            id='next-year-button',
                            n_clicks=0,
                            style={
                                'fontSize': '15px',
                                'padding': '5px 18px'
                            }
                        ),
                    ]
                ),
            ]
        ),
    ]
)

# ================== CALLBACKS ==================

@app.callback(
    Output('season-indices-store', 'data'),
    Input('species-dropdown', 'value'),
    Input('year-dropdown', 'value'),
    Input('pollen-graph', 'clickData'),
    Input('which-boundary', 'value'),
    State('season-indices-store', 'data'),
)
def update_indices(species_name, year, click_data, which_boundary, indices_data):
    sub = get_year_window(species_name, year)
    n = len(sub)
    if n == 0:
        return {'start_idx': 0, 'end_idx': 0}

    ctx = dash.callback_context
    trigger_id = ctx.triggered[0]['prop_id'].split('.')[0] if ctx.triggered else None

    # при смене вида/года — пробуем подгрузить границы из БД
    if indices_data is None or trigger_id in ('species-dropdown', 'year-dropdown', None):
        start_idx, end_idx = 0, n - 1

        start_date_db, end_date_db = db_load_season_bounds(species_name, year)
        if start_date_db is not None and end_date_db is not None:
            idx0_list = sub.index[sub['Дата'] == start_date_db].tolist()
            idx1_list = sub.index[sub['Дата'] == end_date_db].tolist()
            if idx0_list and idx1_list:
                i0 = int(idx0_list[0])
                i1 = int(idx1_list[0])
                start_idx, end_idx = sorted((i0, i1))

        return {'start_idx': start_idx, 'end_idx': end_idx}

    # клик по графику — двигаем начало/конец
    if trigger_id == 'pollen-graph' and click_data is not None:
        clicked_x = click_data['points'][0]['x']
        clicked_date = pd.to_datetime(clicked_x)
        deltas = (sub['Дата'] - clicked_date).abs()
        idx = int(deltas.idxmin())

        start_idx = indices_data.get('start_idx', 0)
        end_idx = indices_data.get('end_idx', n - 1)

        if which_boundary == 'start':
            start_idx = idx
        else:
            end_idx = idx

        return {'start_idx': start_idx, 'end_idx': end_idx}

    return indices_data


@app.callback(
    Output('pollen-graph', 'figure'),
    Output('season-text', 'children'),
    Input('species-dropdown', 'value'),
    Input('year-dropdown', 'value'),
    Input('season-indices-store', 'data'),
)
def update_graph(species_name, year, indices_data):
    if indices_data is None:
        start_idx, end_idx = 0, 0
    else:
        start_idx = indices_data.get('start_idx', 0)
        end_idx = indices_data.get('end_idx', 0)

    fig, start_date, end_date = make_figure(species_name, year, start_idx, end_idx)
    if start_date is None:
        return fig, ""
    text = f"{start_date.date()} — {end_date.date()}"
    return fig, text


@app.callback(
    Output('save-output', 'children'),
    Input('save-button', 'n_clicks'),
    State('species-dropdown', 'value'),
    State('year-dropdown', 'value'),
    State('season-indices-store', 'data'),
    prevent_initial_call=True,
)
def save_season(n_clicks, species_name, year, indices_data):
    sub = get_year_window(species_name, year)
    if sub.empty or indices_data is None:
        return ""
    n = len(sub)
    start_idx = max(0, min(indices_data.get('start_idx', 0), n - 1))
    end_idx = max(0, min(indices_data.get('end_idx', n - 1), n - 1))
    i0, i1 = sorted((start_idx, end_idx))
    start_date = sub.loc[i0, 'Дата']
    end_date = sub.loc[i1, 'Дата']

    try:
        db_save_season_bounds(species_name, year, start_date, end_date)
    except Exception as e:
        return f"Error saving: {e}"

    return ""


@app.callback(
    Output('year-dropdown', 'value'),
    Output('species-dropdown', 'value'),
    Input('prev-year-button', 'n_clicks'),
    Input('next-year-button', 'n_clicks'),
    State('year-dropdown', 'value'),
    State('species-dropdown', 'value'),
    prevent_initial_call=True,
)
def change_year(prev_clicks, next_clicks, current_year, current_species):
    ctx = dash.callback_context
    if not ctx.triggered:
        return current_year, current_species
    button_id = ctx.triggered[0]['prop_id'].split('.')[0]

    combos = []
    for sp in species:
        sub_all = df[df[sp].fillna(0) > 0]
        years_for_sp = sorted(sub_all['Год'].unique().tolist())
        for y in years_for_sp:
            combos.append((sp, int(y)))

    if not combos:
        for sp in species:
            for y in all_years:
                combos.append((sp, int(y)))

    if (current_species, current_year) in combos:
        cur_pair = (current_species, current_year)
    else:
        cur_pair = combos[0]

    idx = combos.index(cur_pair)
    if button_id == 'prev-year-button':
        new_idx = max(idx - 1, 0)
    else:
        new_idx = min(idx + 1, len(combos) - 1)
    new_species, new_year = combos[new_idx]
    return int(new_year), new_species


if __name__ == '__main__':
    app.run(debug=True)


# In[ ]:




