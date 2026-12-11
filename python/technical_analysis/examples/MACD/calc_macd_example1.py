# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
import numpy as np
import pandas as pd

# Example: Assuming 'df' is a pandas DataFrame with a 'Close' price column
# df = pd.read_csv('your_data.csv')

def calculate_macd(
    df, fast=12, slow=26, signal=9
):  # Define fast, slow, and signal periods
  # 1. Calculate fast and slow EMAs
  ema_fast = df['Close'].ewm(span=fast, adjust=False).mean()
  ema_slow = df['Close'].ewm(span=slow, adjust=False).mean()

  # 2. Compute MACD line and Signal line
  df['MACD'] = ema_fast - ema_slow
  df['Signal_Line'] = df['MACD'].ewm(span=signal, adjust=False).mean()
  df['Histogram'] = df['MACD'] - df['Signal_Line']

  # 3. Detect Crossovers
  # Bullish crossover: MACD crosses ABOVE Signal Line
  df['Bullish_Cross'] = (df['MACD'] > df['Signal_Line']) & (
      df['MACD'].shift(1) <= df['Signal_Line'].shift(1)
  )

  # Bearish crossover: MACD crosses BELOW Signal Line
  df['Bearish_Cross'] = (df['MACD'] < df['Signal_Line']) & (
      df['MACD'].shift(1) >= df['Signal_Line'].shift(1)
  )

  return df


# Apply function
# df = calculate_macd(df)

# Filter rows where a crossover happened
# bullish_signals = df[df['Bullish_Cross']]
# bearish_signals = df[df['Bearish_Cross']]
