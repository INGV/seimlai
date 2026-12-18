#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Mon Feb 16 11:16:16 2026

@author: rossella.fonzetti
"""

import pandas as pd
import os
from seimlai.context import ensure_initial_directories

########################################################################
# This script filters the best location of the GaMMA seismic catalog, 
# selecting the seismic events with at least a min P and min S.
# After the filtering, the files for Hypoellipse absolute location are provided.
########################################################################

def _apply_context(ctx):
    globals().update(ctx.legacy_globals())


def _load_filtered_inputs():
    # --- Derived paths from runtime context ---
    os.makedirs(h71_filtered_dir, exist_ok=True)

    # FILE PATHS (derived from config variables)
    date_tag_val = date_tag if "date_tag" in globals() else f"{year}_{start_day:03d}_{end_day:03d}"
    filecat = os.path.join(output_dir, f"seismic_catalog_with_latlon_{date_tag_val}.csv")
    filepic = os.path.join(output_dir, f"gamma_pick_grouped_{date_tag_val}.csv")
    if not os.path.exists(filecat):
        legacy_cat = os.path.join(output_dir, f"seismic_catalog_with_latlon_{year}_{start_day}_{end_day}.csv")
        if os.path.exists(legacy_cat):
            filecat = legacy_cat
    if not os.path.exists(filepic):
        legacy_pic = os.path.join(output_dir, f"gamma_pick_grouped_{year}_{start_day}_{end_day}.csv")
        if os.path.exists(legacy_pic):
            filepic = legacy_pic

    # READ FILES
    catalog_df = pd.read_csv(filecat)
    df_picks = pd.read_csv(filepic)

    catalog_df['time'] = pd.to_datetime(catalog_df['time'])
    catalog_df = catalog_df.sort_values('time')

    df_picks['timestamp'] = pd.to_datetime(df_picks['timestamp'])
    df_event_time = catalog_df[['event_index', 'time']].copy()
    df_event_time.columns = ['event_idx', 'origin_time']
    df_picks = df_picks.merge(df_event_time, on='event_idx', how='left')
    df_picks = df_picks.sort_values(['origin_time', 'timestamp']).reset_index(drop=True)

    df_picks['type'] = df_picks['type'].str.lower()
    grouped = df_picks.groupby(['event_idx', 'type']).size().unstack(fill_value=0)
    grouped.columns.name = None
    grouped = grouped.rename(columns={'p': 'num_p', 's': 'num_s'})

    valid_events = grouped[(grouped['num_p'] >= h71_min_p) & (grouped['num_s'] >= h71_min_s)].copy()
    print(f"Number of filtered events: {len(valid_events)} out of {df_picks['event_idx'].nunique()}")


    filtered_picks_df = df_picks[df_picks['event_idx'].isin(valid_events.index)]
    filtered_picks_df = filtered_picks_df.merge(valid_events, left_on='event_idx', right_index=True)
    return catalog_df, filtered_picks_df

def format_time(time_str):
    dt = pd.to_datetime(time_str)
    year = dt.strftime('%y')
    month = dt.strftime('%m')
    day = dt.strftime('%d')
    hour = dt.strftime('%H')
    minute = dt.strftime('%M')
    sec = dt.strftime('%S.%f')[:5]
    if sec.startswith('0'):
        sec = sec[1:]
    return year, month, day, hour, minute, sec

def write_phs(filtered_picks_df, catalog_df, filtered_dir, filename="out.phs"):
    output_file = os.path.join(filtered_dir, filename)

    # --- Associate origin time and filtered picking ---
    filtered_picks_df = filtered_picks_df.copy()
    filtered_picks_df["origin_time"] = filtered_picks_df["event_idx"].map(
        catalog_df.set_index("event_index")["time"]
    )

    # Sort
    filtered_picks_df = filtered_picks_df.sort_values(["origin_time", "timestamp"])

    with open(output_file, 'w') as f:
        for event_id, group in filtered_picks_df.groupby('event_idx', sort=False):
            group = group.sort_values("timestamp")
            
            for station, station_df in group.groupby('id', sort=False):
                station_df = station_df.sort_values("timestamp")
                row = [' '] * 112

                station_name = str(station).strip()
                station_4ch = station_name[:4].rjust(4)
                for i, ch in enumerate(station_4ch):
                    row[i] = ch
                if len(station_name) > 4:
                    row[77] = station_name[4]

                p_row = station_df[station_df['type'].str.lower() == 'p']
                s_row = station_df[station_df['type'].str.lower() == 's']

                if not p_row.empty:
                    p_time = p_row.iloc[0]['timestamp']
                    prob_p = float(p_row.iloc[0]['prob'])
                    is_fictitious = False
                elif not s_row.empty:
                    s_time = pd.to_datetime(s_row.iloc[0]['timestamp']) 
                    p_time = (s_time - pd.Timedelta(seconds=5)).isoformat()
                    prob_p = -9.999999
                    is_fictitious = True
                else:
                    p_time = None
                    prob_p = -9.999999
                    is_fictitious = True

                if p_time is not None:
                    p_dt = pd.to_datetime(p_time)
                    row[4:6] = list("EP")
                    row[7] = '0'
                    y, mo, d, h, mi, s = format_time(p_time)
                    row[9:11]  = list(y)
                    row[11:13] = list(mo)
                    row[13:15] = list(d)
                    row[15:17] = list(h)
                    row[17:19] = list(mi)
                    sec = f"{float(s):5.2f}".rjust(5)
                    row[19:24] = list(sec)
                    if is_fictitious:
                        row[81:89] = list(f"{-9.999999:8.6f}")
                    else:
                        row[82:90] = list(f"{prob_p:8.6f}")
                else:
                    p_dt = None
                    row[81:89] = list(f"{-9.999999:8.6f}")

                if not s_row.empty:
                    row[36:38] = list("ES")
                    s_dt = pd.to_datetime(s_row.iloc[0]['timestamp'])
                    
                    if p_dt is not None:
                        p_min_start = p_dt.replace(second=0, microsecond=0)
                        diff = s_dt - p_min_start
                        s_sec_value = diff.total_seconds()
                    else:
                        s_sec_value = s_dt.second + s_dt.microsecond / 1e6
                        
                    s_sec_str = f"{s_sec_value:5.2f}".rjust(5)
                    row[31:36] = list(s_sec_str)
                    row[39] = '0'
                    prob_s = float(s_row.iloc[0]['prob'])
                    row[92:100] = list(f"{prob_s:8.6f}")
                else:
                    row[91:99] = list(f"{-9.999999:8.6f}")

                row[106:112] = list(str(event_id).rjust(6))
                f.write(''.join(row) + '\n')

            sep = [' '] * 112
            sep[17:19] = list("10")
            f.write(''.join(sep) + '\n')


def format_hypo71_coords(value, is_lat=True):
    degrees = int(abs(value))
    minutes = (abs(value) - degrees) * 60
    hemi = 'N' if is_lat and value >= 0 else 'S' if is_lat else 'E' if value >= 0 else 'W'
    min_str = f"{minutes:.2f}".rjust(5) if minutes < 10 else f"{minutes:05.2f}"
    return f"{degrees}{hemi}{min_str}"

def write_h71_file(catalog_df, filtered_picks_df, output_path):
    event_ids = filtered_picks_df['event_idx'].unique()
    
    # Sort catalog using origin time
    filtered_catalog_df = catalog_df[catalog_df['event_index'].isin(event_ids)].copy()
    filtered_catalog_df["time"] = pd.to_datetime(filtered_catalog_df["time"])
    filtered_catalog_df = filtered_catalog_df.sort_values("time")

    with open(output_path, "w") as f:
        row = [' '] * 60
        event_count = f"{len(filtered_catalog_df):>10}"[:10]
        row[9:18] = list(event_count)
        f.write("".join(row) + "\n") 

        for _, ev in filtered_catalog_df.iterrows():
            row = [' '] * 60

            dt = pd.to_datetime(ev["time"])
            date_str = dt.strftime("%y%m%d")
            time_str = dt.strftime("%H%M")
            sec_str = f"{dt.second + dt.microsecond/1e6:5.2f}".rjust(5)

            lat_str = format_hypo71_coords(float(ev["latitude"]), is_lat=True).ljust(8)
            lon_str = format_hypo71_coords(float(ev["longitude"]), is_lat=False).ljust(8)

            mag_str = f"{float(ev['magnitude']):5.2f}".rjust(6)
            depth_val = f"{float(ev['z(km)']):.2f}"
            depth_float = float(ev['z(km)'])

            eid_str = str(int(ev["event_index"])).rjust(6)

            row[0:6]    = list(date_str)
            row[7:11]   = list(time_str)
            row[12:17]  = list(sec_str)
            row[18:26]  = list(lat_str)
            row[28:36]  = list(lon_str)

            if depth_float < 10:
                depth_pos = 39
            elif depth_float < 100:
                depth_pos = 38
            else:
                depth_pos = 37
            row[depth_pos:43] = list(depth_val.rjust(43 - depth_pos))

            row[46:50]  = list(mag_str)
            row[52:58]  = list(eid_str)

            f.write("".join(row) + "\n")

def prob_to_weight(prob_str):
    try:
        val = float(prob_str)
        if val == -9.999999: 
            return '4'
        if val >= 0.95:
            return '0'
        elif val >= 0.80:
            return '1'
        elif val >= 0.60:
            return '2'
        else:
            return '3'
    except:
        return ''

def convert_phs_file(file_input, file_output, debug=False):
    event_id = 1

    with open(file_input, 'r') as fin, open(file_output, 'w') as fout:
        for idx, input_line in enumerate(fin):
            original = input_line.rstrip('\n')

            if original.strip() == '':
                fout.write('\n')
                continue

            is_separator = original.strip().startswith("10") or original[0:10].strip() == ''
            line = original.ljust(113)
            output_line = list(line)

            phase_p = line[4:6]
            phase_s = line[36:38]
            time_p = line[9:24].strip()
            time_s = line[31:36].strip()
            
            prob_p_full = line[81:90].strip()
            if prob_p_full.startswith('-9'): 
                prob_p = "-9.999999"
            else: 
                prob_p = line[82:90].strip()

            prob_s = line[92:100].strip()

            weight_p = prob_to_weight(prob_p) if time_p != '' else ''
            weight_s = prob_to_weight(prob_s) if time_s != '' else ''

            if phase_p == 'EP' and weight_p != '':
                output_line[7] = weight_p
            if phase_s == 'ES' and weight_s != '':
                output_line[39] = weight_s

            if not is_separator:
                id_str = f"{event_id:6d}"
                output_line[107:113] = list(id_str)
            else:
                event_id += 1 

            if debug and idx < 10:
                print(f"[DEBUG] Line {idx:03d} | P={prob_p} -> {weight_p} | S={prob_s} -> {weight_s}")

            fout.write(''.join(output_line).rstrip() + '\n')

def convert_h71_ids(input_path):
    with open(input_path, "r") as f:
        lines = f.readlines()

    header = lines[0]
    body_lines = lines[1:]

    output_lines = [header]
    id_map = {}
    new_id = 1

    for line in body_lines:
        row = list(line.rstrip('\n'))
        original_id = "".join(row[52:58]).strip()

        if original_id not in id_map:
            id_map[original_id] = str(new_id).rjust(6)
            new_id += 1

        row[52:58] = list(id_map[original_id])
        output_lines.append("".join(row) + "\n")

    output_path = input_path.replace(".h71", "_conv.h71")
    with open(output_path, "w") as f_out:
        f_out.writelines(output_lines)

    print(f"Updated H71 file saved in: {output_path}")

def dec_to_degmin(dec_deg, is_lat=True):
    """
    Convert decimal degrees to degrees + minutes format.
    Example: 42.8295 -> '42N49.77'
    """
    limit = 90 if is_lat else 180
    if not -limit <= dec_deg <= limit:
        coordinate = "latitude" if is_lat else "longitude"
        raise ValueError(f"Invalid station {coordinate}: {dec_deg}")

    absolute = abs(dec_deg)
    degrees = int(absolute)
    minutes = round((absolute - degrees) * 60, 2)
    if minutes == 60:
        degrees += 1
        minutes = 0.0

    direction = ('N' if dec_deg >= 0 else 'S') if is_lat else ('E' if dec_deg >= 0 else 'W')
    degree_field = f"{degrees:02d}" if is_lat else f"{degrees:3d}"
    return f"{degree_field}{direction}{minutes:05.2f}"


def convert_station_file_for_hypoellipse():
    df = pd.read_csv(stations_csv_path, dtype={"station": str})
    os.makedirs(h71_filtered_dir, exist_ok=True)
    output_path = os.path.join(h71_filtered_dir, "all.he")
    write_station_file(df, output_path)
    os.makedirs(dd_dir, exist_ok=True)
    print(f"Station file saved in: {output_path}")


def write_station_file(df, output_path):
    lines = []
    seen = set()
    for _, row in df.iterrows():
        code = str(row["station"]).strip() if pd.notna(row["station"]) else ""
        if not (1 <= len(code) <= 5 and code.isascii() and code.isalnum()):
            raise ValueError(f"Invalid HypoEllipse station code: {code!r}")
        if code in seen:
            raise ValueError(f"Duplicate station code in stations.csv: {code}")
        seen.add(code)

        station = f" {code}" if len(code) == 3 else f"{code[:4]:<4}"
        lat = dec_to_degmin(row["latitude"], is_lat=True)
        lon = dec_to_degmin(row["longitude"], is_lat=False)
        elevation = int(round(row["elevation"]))
        if len(str(elevation)) > 5:
            raise ValueError(f"Station {code} elevation does not fit the HypoEllipse field.")

        location = f"{station}{lat} {lon}{elevation:5d}"
        settings = f"{station}*{0:6d}{1.0:10.2f}"
        if len(code) == 5:
            # HypoEllipse's station extension occupies column 80.
            location = location.ljust(79) + code[4]
            settings = settings.ljust(79) + code[4]
        lines.extend((location, settings))

    with open(output_path, "w") as f:
        for line in lines:
            f.write(line + "\n")

def run(ctx):
    ensure_initial_directories(ctx)
    _apply_context(ctx)
    catalog_df, filtered_picks_df = _load_filtered_inputs()

    write_phs(filtered_picks_df, catalog_df, h71_filtered_dir)

    output_h71 = os.path.join(h71_filtered_dir, "out.h71")
    write_h71_file(catalog_df, filtered_picks_df, output_h71)

    phs_input = os.path.join(h71_filtered_dir, "out.phs")
    phs_output = os.path.join(h71_filtered_dir, "out_conv.phs")
    convert_phs_file(phs_input, phs_output, debug=False)

    convert_h71_ids(os.path.join(h71_filtered_dir, "out.h71"))
    convert_station_file_for_hypoellipse()


def main():
    from seimlai.context import build_context

    run(build_context("user_configuration/config.yaml"))


run_absolute_location_prep = run


if __name__ == "__main__":
    main()
