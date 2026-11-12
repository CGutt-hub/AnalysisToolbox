"""Asymmetry Analyzer Module - Generic, strict fail-fast implementation."""
import os, sys, polars as pl, numpy as np

def log_info(msg: str):  print(f"[asymmetry] INFO: {msg}")
def log_error(msg: str): print(f"[asymmetry] ERROR: {msg}")

def compute_asymmetry(ip: str, 
                      target_cols: list[str],
                      pairs: list[tuple[str, str]], 
                      mode: str) -> str:
    log_info(f"Asymmetry analysis execution: {ip}, pairs={pairs}, mode={mode}")
    
    if not os.path.exists(ip) or os.path.getsize(ip) <= 12:
        log_error(f"Input file not found or empty: {ip}")
        sys.exit(1)

    if mode not in ('log', 'subtraction'):
        log_error(f"Invalid mode '{mode}'. Must be 'log' or 'subtraction'.")
        sys.exit(1)

    if not target_cols:
        log_error("Target columns list must be explicitly declared.")
        sys.exit(1)

    if not pairs:
        log_error("No channel/region pairs specified for asymmetry analysis.")
        sys.exit(1)

    try:
        df = pl.read_parquet(ip)
    except Exception as e:
        log_error(f"Failed to read parquet dataset: {e}")
        sys.exit(1)

    if df.height == 0:
        log_error("Input dataset is empty.")
        sys.exit(1)

    # Filter out 'frequency' from target_cols (for backward compatibility)
    target_cols = [c for c in target_cols if c != 'frequency']
    missing_targets = [c for c in target_cols if c not in df.columns]
    if missing_targets:
        log_error(f"Declared target/metadata columns missing from dataset: {missing_targets}")
        sys.exit(1)

    # Validate channel_col
    # Ensure 'channel' column exists (from spectrum_analyzer.py output)
    if 'channel' not in df.columns:
        log_error("Column 'channel' missing from dataset. Ensure input is from spectrum_analyzer.py.")
        sys.exit(1)

    if df['channel'].null_count() > 0:
        log_error("Null values detected in 'channel' column.")
        sys.exit(1)

    # Define frequency bands and their corresponding columns (must match spectrum_analyzer.py) in fixed order (low to high)
    freq_bands = [
        ('delta', 'delta_power'),
        ('theta', 'theta_power'),
        ('alpha', 'alpha_power'),
        ('beta', 'beta_power'),
        ('gamma', 'gamma_power')
    ]
    
    # Ensure required columns are present
    required_cols = ['condition', 'epoch_id']
    missing_cols = [col for col in required_cols if col not in df.columns]
    if missing_cols:
        log_error(f"Required columns missing from dataset: {missing_cols}")
        sys.exit(1)
    
    group_keys = [c for c in required_cols if c in df.columns]

    records = []
    grouped = df.group_by(group_keys)

    for keys, sub_df in grouped:
        key_dict = dict(zip(group_keys, keys if isinstance(keys, tuple) else [keys]))
        
        # Process each frequency band in fixed order (low to high)
        for band, freq_col in freq_bands:
            if freq_col not in sub_df.columns:
                log_info(f"Frequency band column '{freq_col}' not found in dataset. Skipping.")
                continue
            
            ch_val_map = dict(zip(sub_df['channel'].to_list(), sub_df[freq_col].to_list()))
            
            # Store asymmetry values for each pair
            pair_asymmetries = []
            
            for pair in pairs:
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    log_error(f"Invalid pair format encountered: {pair}. Expected 2-element tuple or list.")
                    sys.exit(1)
                left, right = pair
                if left in ch_val_map and right in ch_val_map:
                    v_left = float(ch_val_map[left])
                    v_right = float(ch_val_map[right])

                    if mode == 'log':
                        if v_left <= 0 or v_right <= 0:
                            log_error(f"Log asymmetry encountered non-positive value: {left}={v_left}, {right}={v_right}")
                            sys.exit(1)
                        asym = np.log(v_right) - np.log(v_left)
                    elif mode == 'subtraction':
                        asym = v_left - v_right
                    
                    pair_asymmetries.append(asym)
            
            # Average asymmetry across all pairs for this frequency band
            if pair_asymmetries:
                key_dict[f"{band}_asym"] = float(np.mean(pair_asymmetries))
        
        # Add metadata
        key_dict['pair'] = f"{pairs[0][0]}_{pairs[0][1]}"  # Assuming one pair
        key_dict['mode'] = mode
        records.append(key_dict)

    if not records:
        log_error("No pair matching succeeded for asymmetry computation.")
        sys.exit(1)

    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_asymmetry.parquet")
    pl.DataFrame(records).write_parquet(out_file, compression='gzip')

    log_info(f"Output generated: {out_file}")
    print(out_file)
    return out_file

if __name__ == '__main__':
    if len(sys.argv) < 6 or len(sys.argv) > 7:
        log_error(f"CRITICAL: Exact parameters required (received {len(sys.argv)-1}, expected 5 or 6): <input.parquet> <target_cols_str> <pairs_str> <mode> <channel_col> [value_col]")
        sys.exit(1)
        
    input_file = sys.argv[1]
    target_cols = [c.strip(" '\"\\") for c in sys.argv[2].split(',') if c.strip(" '\"\\")]
    
    raw_pairs = sys.argv[3].strip(" '\"\\")
    pairs_list = []
    try:
        for pair_str in raw_pairs.split(','):
            pair_str = pair_str.strip()
            if not pair_str:
                continue
            if ':' not in pair_str:
                log_error(f"CRITICAL: Invalid pair format '{pair_str}'. Expected 'LEFT:RIGHT'.")
                sys.exit(1)
            left, right = pair_str.split(':', 1)
            pairs_list.append((left.strip(" '\"\\"), right.strip(" '\"\\")))
    except Exception as e:
        log_error(f"CRITICAL: Failed to parse pairs argument '{raw_pairs}': {e}")
        sys.exit(1)

    if not pairs_list:
        log_error("CRITICAL: No valid pairs parsed from fai_pairs argument.")
        sys.exit(1)

    mode = sys.argv[4].strip(" '\"\\")
    ch_col = sys.argv[5].strip(" '\"\\")

    # Call compute_asymmetry without channel_col
    compute_asymmetry(input_file, target_cols=target_cols, pairs=pairs_list, mode=mode)