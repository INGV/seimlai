#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Tue Jul 29 09:10:01 2025

@author: rossella.fonzetti
"""

#################################################################################
# This script uses GaMMA associator (Zhu et al., 2022) to associate picks to a single event
# A raw seismic catalog  and associated picks file will be provided.
################################################################################

#import libraries
import os
from math import ceil, floor

import obspy
from obspy.clients.fdsn import Client
from obspy import UTCDateTime
from obspy.core.utcdatetime import UTCDateTime
from obspy.signal.filter import bandpass
from obspy.geodetics import gps2dist_azimuth
from pyproj import Transformer
import pandas as pd
import numpy as np
from collections import Counter
from tqdm import tqdm
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import seaborn as sns
import torch
import warnings
from gamma.utils import association

sns.set(font_scale=1.2)
sns.set_style("ticks")


def _apply_context(ctx):
    globals().update(ctx.legacy_globals())


def association_projection(ctx, *, use_config_bounds=False):
    """Build the projection and consistent search bounds for the association."""
    geography = ctx.raw.geography
    west = float(geography["minlongitude"])
    east = float(geography["maxlongitude"])
    south = float(geography["minlatitude"])
    north = float(geography["maxlatitude"])
    if not (-180 <= west < east <= 180 and -80 <= south < north <= 84):
        raise ValueError("Automatic UTM requires ordered longitude and latitude bounds within the UTM domain.")

    longitude = (west + east) / 2
    latitude = (south + north) / 2
    zone = min(60, floor((longitude + 180) / 6) + 1)
    epsg = (32600 if latitude >= 0 else 32700) + zone
    projection = Transformer.from_crs(4326, epsg, always_xy=True)
    if use_config_bounds:
        config = dict(ctx.derived.gamma_config)
        print(f"GaMMA projection: EPSG:{epsg} | x (km): {config['x(km)']} | y (km): {config['y(km)']}")
        return projection, config
    xmin, ymin, xmax, ymax = projection.transform_bounds(west, south, east, north, errcheck=True)
    xlim = (floor(xmin / 1000), ceil(xmax / 1000))
    ylim = (floor(ymin / 1000), ceil(ymax / 1000))

    config = dict(ctx.derived.gamma_config)
    config["x(km)"] = xlim
    config["y(km)"] = ylim
    config["bfgs_bounds"] = (
        (xlim[0] - 1, xlim[1] + 1),
        (ylim[0] - 1, ylim[1] + 1),
        *config["bfgs_bounds"][2:],
    )
    if config.get("eikonal") is not None:
        config["eikonal"] = {**config["eikonal"], "xlim": xlim, "ylim": ylim}
    print(f"GaMMA projection: EPSG:{epsg} | x (km): {xlim} | y (km): {ylim}")
    return projection, config


def associate_picks(picks, stations, config):
    """Run GaMMA on one set of observations without catalog or plot I/O."""
    if picks.empty:
        return [], []
    return association(picks, stations, config, method=config["method"])


def run(ctx):
    _apply_context(ctx)
    station_projection, config = association_projection(ctx)
    # Set GMT library path before importing pygmt

    # Define output directory
    os.makedirs(output_dir, exist_ok=True)

    #FUNCTIONS TO READ STATION FILE AND CONVERT COORDINATES
    def process_stations(file_path):
        stations_df = pd.read_csv(file_path)
        
        # Project station coordinates for association
        stations_df["x(km)"], stations_df["y(km)"] = zip(
            *stations_df.apply(lambda row: station_projection.transform(row["longitude"], row["latitude"]), axis=1)
        )
        # km conversion
        stations_df["x(km)"] /= 1e3
        stations_df["y(km)"] /= 1e3  
    
        return stations_df
    
    
    # UPLOAD PICKS FILE
    date_tag_val = date_tag if "date_tag" in globals() else f"{year}_{start_day:03d}_{end_day:03d}"
    sorted_file = os.path.join(output_picks_dir, f"{date_tag_val}_picks_sort.csv")
    if not os.path.exists(sorted_file):
        start_str = start_day_str if "start_day_str" in globals() else f"{start_day:03d}"
        end_str = end_day_str if "end_day_str" in globals() else f"{end_day:03d}"
        legacy_candidates = [
            os.path.join(output_picks_dir, f"{year}_{start_str}_{end_str}_picks_sort.csv"),
            os.path.join(output_picks_dir, f"{start_day}_{end_day}_{year}_picks_sort.csv"),
            os.path.join(output_picks_dir, f"{start_str}_{end_str}_{year}_picks_sort.csv"),
        ]
        for cand in legacy_candidates:
            if os.path.exists(cand):
                sorted_file = cand
                break

    if not os.path.exists(sorted_file):
        print(f"Sorted picks file not found for current date range ({starttime.date} to {endtime.date}). Running run_sort_picks...")
        from seimlai.phase_picking import run_sort_picks
        run_sort_picks(ctx)
        sorted_file = os.path.join(output_picks_dir, f"{date_tag_val}_picks_sort.csv")

    print(f"Reading picks file: {sorted_file}")
    picks_df = pd.read_csv(sorted_file, sep=",", parse_dates=["Datetime"])
    if "Amp" not in picks_df.columns and "Amplitude" in picks_df.columns:
        picks_df = picks_df.rename(columns={"Amplitude": "Amp"})
    # Extract network and station name
    # Extract station name from dot-notation if present (e.g. "IV.INTR." -> "INTR")
    # If names are already clean (e.g. "ED01"), leave them as-is
    if picks_df["Station"].str.contains(r"\.").any():
        #picks_df["Network"] = picks_df["Station"].str.split(".").str[0]
        picks_df["Station"] = picks_df["Station"].str.split(".").str[-2]
    
    # Change network and station columns position
    picks_df = picks_df[["Julian_Day", "Station", "Datetime", "Probability", "Amp","Wave_Type"]]
    
    # Dataframe creation
    pick_df = []
    for _, row in picks_df.iterrows():
        pick_df.append({
            "id": row['Station'], #Station Name
            "timestamp": row["Datetime"], # Arrival time
            "prob": row["Probability"],  # PhaseNet probability
            "amp": row["Amp"],  #phase amplitude
            "type": row["Wave_Type"].lower() # waves type (p or s)
        })
    pick_df = pd.DataFrame(pick_df)
    
    #UPLOAD STATIONS FILE
    stations_df = process_stations(stations_csv_path)
    stations_df["elevation"] = pd.to_numeric(stations_df["elevation"], errors="coerce")
    
    station_df = pd.DataFrame({
        "id": stations_df["station"],
        "longitude": stations_df["longitude"],
        "latitude": stations_df["latitude"],
        "elevation(m)": stations_df["elevation"],
        "x(km)": stations_df["x(km)"],
        "y(km)": stations_df["y(km)"],
        "z(km)": -stations_df["elevation"] / 1000  
    })
    
    #RUN GaMMA ASSOCIATOR
    os.environ["PYTHONWARNINGS"] = "ignore"
    warnings.filterwarnings("ignore")
    
    # Ensure both id columns are strings to prevent merge errors in GaMMA
    pick_df["id"] = pick_df["id"].astype(str)
    station_df["id"] = station_df["id"].astype(str)

    phase_counts = pick_df.groupby(["id", "type"]).size().unstack(fill_value=0)
    print(f"GaMMA input: {len(pick_df)} picks from {pick_df['id'].nunique()} stations; "
          f"{station_df['id'].nunique()} stations in station metadata")
    print("Picks per station and phase:")
    print(phase_counts.to_string())
    print("GaMMA settings: " + ", ".join(
        f"{key}={config[key]}" for key in (
            "method", "use_dbscan", "dbscan_eps", "dbscan_min_samples", "use_amplitude",
            "min_picks_per_eq", "min_p_picks_per_eq", "min_s_picks_per_eq",
            "max_sigma11", "max_sigma22", "max_sigma12",
        )
    ))
    
    catalogs, assignments = associate_picks(pick_df, station_df, config)
    catalog = pd.DataFrame(catalogs)
    if catalog.empty:
        print("ERROR: GaMMA association returned 0 events!")
        print(f"  Input picks: {len(pick_df)}")
        matched = pick_df["id"].isin(station_df["id"]).sum()
        print(f"  Picks matching a station: {matched}/{len(pick_df)}")
        if matched < len(pick_df):
            print("  Check that pick station IDs match station_df IDs.")
        else:
            print("  Station IDs match; check station coverage, pick timing and GaMMA settings.")
        raise SystemExit(1)
    assignments = pd.DataFrame(assignments, columns=["pick_idx", "event_idx", "prob_gamma"])
    
    # SAVE Raw CATALOG with km coordinates
    catalog_file_in=os.path.join(output_dir, f"seismic_catalog_{date_tag_val}.csv")
    catalog.to_csv(catalog_file_in, index=False)
    
    # Save picks 
    assignments["pick_idx"] = assignments["pick_idx"].astype(int)
    assignments["event_idx"] = assignments["event_idx"].astype(int)   
    if pick_df.index.dtype != 'int64':
        pick_df = pick_df.reset_index()   
    missing_picks = set(pick_df.index) - set(assignments["pick_idx"])
    if missing_picks:
        print(f"Warning: {len(missing_picks)} pick_idx values were not found in assignments!")
    picks_with_events = pick_df.merge(assignments, left_index=True, right_on="pick_idx", how="left")
    picks_with_events["event_idx"] = picks_with_events["event_idx"].fillna(-1).astype(int)  
    picks_with_events = picks_with_events.merge(catalog, left_on="event_idx", right_on="event_index", how="left") 
    missing_events = set(picks_with_events["event_idx"]) - set(catalog["event_index"])
    if missing_events:
        print(f"Warning: {len(missing_events)} event_idx values do not match the catalog!")
    picks_with_events.drop(columns=["event_index"], inplace=True, errors="ignore")
    picks_with_events = picks_with_events[["id", "timestamp", "prob", "amp", "type", "event_idx", "prob_gamma"]]
    # Save all picks (the id .-1 is referred to un-associated picks)
    output_gamma_picks = os.path.join(output_dir, f"gamma_pick_{date_tag_val}.csv")
    picks_with_events.to_csv(output_gamma_picks, index=False)
    
    print(f"Picks saved in {output_gamma_picks}!")
    
    # --------------------------------------
    # Save only associated picks
    gamma_picks = picks_with_events.copy()
    associated_picks = gamma_picks[gamma_picks["event_idx"] != -1].copy()
    associated_picks = associated_picks.sort_values(by=["event_idx", "timestamp"])
    output_associated_picks = os.path.join(output_dir, f"gamma_pick_grouped_{date_tag_val}.csv")
    associated_picks.to_csv(output_associated_picks, index=False)
    
    print(f"Associated picks saved in {output_associated_picks}!")
    
    #CONVERT FROM km to ° COORDINATES 
    x_col = "x(km)" if "x(km)" in catalog.columns else "x"
    y_col = "y(km)" if "y(km)" in catalog.columns else "y"
    lon_lat = [
        station_projection.transform(x * 1e3, y * 1e3, direction="INVERSE")
        for x, y in zip(catalog[x_col], catalog[y_col])
    ]
    catalog["longitude"] = [coord[0] for coord in lon_lat]
    catalog["latitude"] = [coord[1] for coord in lon_lat]
    
    # Replace kilometre coordinates with geographic coordinates.
    catalog = catalog.drop(columns=[x_col, y_col])
    catalog_file=os.path.join(output_dir, f"seismic_catalog_with_latlon_{date_tag_val}.csv")
    #Save catalog with correct coordinates
    catalog.to_csv(catalog_file, index=False)
    print("Seismic catalog saved in seismic_catalog_with_latlon.csv with longitude and latitude only.")
    
    # Generate the map after the catalog and picks have been saved.
    if GMT_LIBRARY_PATH:
        os.environ["GMT_LIBRARY_PATH"] = GMT_LIBRARY_PATH
    import pygmt
    pygmt.config(GMT_VERBOSE="q")
    region = plot_region
    
    # 2. Figure
    fig = pygmt.Figure()
    
    # 3. Topography Colormap 
    pygmt.makecpt(cmap="gray", series=[-1000, 3000,1], truncate="0.4/1.0",continuous=True)
    
    map_title = plot_map_title

    # 4. Topography with realistic shading
    fig.grdimage(
        grid=GMT_GRID_PATH,  # your grd file or @
        region=region,
        projection="M6i",
        shading="+a135+nt0.6",
        cmap=True,
        frame=["af", f'+t"{map_title}"']
    )
    
    # 5. Coastlines 
    fig.coast(shorelines="1/0.25p,black", resolution="h")
    
    # 6. Depth colormap (continuous viridis)
    minimum_depth = float(catalog["z(km)"].min())
    maximum_depth = float(catalog["z(km)"].max())
    pygmt.makecpt(
        cmap="viridis",
        series=[minimum_depth, max(maximum_depth, minimum_depth + 1), 1],
        continuous=True,
    )
    
    # 7. Plot earthquakes (viridis, no black outline)
    fig.plot(
        x=catalog["longitude"],
        y=catalog["latitude"],
        style="c0.06c",
        fill=catalog["z(km)"],
        cmap=True,
        pen=False,            
        transparency=20
    )
    
    # 8. Seismic stations
    fig.plot(
        x=station_df["longitude"],
        y=station_df["latitude"],
        style="t0.25c",
        fill="red",
        pen="black"
    )
    
    # 9. Depth colorbar (below the map)
    fig.colorbar(
        position="JBC+o2.0c/1.4c+w8c/0.4c+h",  # bottom center, offset vertical -1.4c
        frame='af+l"Depth (km)"'
    )
    
    # 10. Topography colorbar (top right) — [commented out]
    #fig.colorbar(
    #    position="JTR+o-1.8c/0c+w0.3c/3c+v",  # vertical
    #    frame='af+l"Elevation (m)"'
    #)
    
    # 11. Scale bar (50 km, bottom left)
    fig.basemap(map_scale="jBL+o0.3c/-1.5c+w10k+f+l")
    
    # 12. Inset map of Italy centered on the Apennines
    west, east, south, north = region
    if 8 <= west < east <= 17 and 37 <= south < north <= 47:
        with fig.inset(position="jTR+w3.5c+o0.3c", box="+gwhite+p1p,black"):
            fig.coast(
                region=[8, 17, 40.5, 47],
                projection="M3.5c",
                land="gray85",
                water="white",
                shorelines="0.25p,black"
            )
            rect = [
                [region[0], region[2]],
                [region[1], region[2]],
                [region[1], region[3]],
                [region[0], region[3]],
                [region[0], region[2]],
            ]
            fig.plot(data=rect, pen="1p,red")
    
    # Save plot 
    output_file = os.path.join(output_dir, f"catalog_{date_tag_val}.pdf")
    fig.savefig(output_file, dpi=300)
    


def main():
    from seimlai.context import build_context

    run(build_context("user_configuration/config.yaml"))


run_association = run


if __name__ == "__main__":
    main()
