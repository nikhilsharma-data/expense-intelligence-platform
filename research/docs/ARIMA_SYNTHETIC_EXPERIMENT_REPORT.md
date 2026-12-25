# ARIMA Synthetic Experiment: Reproducibility and Results

**Run:** 2026-11-16 · Python 3.11.9 · statsmodels 0.15.0 · NumPy 2.4.6. **Data:** deterministic synthetic data only; no personal transactions, database, or hosted services.

This report records the existing research experiment without changing its model or evaluation methodology. Figures are preliminary synthetic benchmark results, not estimates of real-world forecasting accuracy.

## Protocol and chronological windows

| Segment | Dates | Origins | History available at origin |
|---|---|---:|---|
| Initial training history | 2018-01–2020-12 | — | 36 months |
| Validation | 2021-01–2021-12 | t=36–47 | 36–47 months; each fit sees only `values[:t]` |
| Independent test | 2022-01–2022-12 | t=48–59 | 48–59 months; prior observed test months enter later rolling origins only |

Each origin forecasts from the strictly prior history; targets start at the origin. Per profile, each split has 12 one-month origins, 10 complete overlapping 3-month origins (36–45 or 48–57), and four non-overlapping 3-month origins (36,39,42,45 or 48,51,54,57). Across 20 profiles this is 240, 200, and 80 windows per split, respectively. The 3-month windows use target totals; overlapping windows reuse months, so non-overlapping results are also reported.

## Synthetic profiles and reproducibility

- Fixed seed: `73921`. Each profile uses `numpy.random.default_rng(numpy.random.SeedSequence([seed, profile_index]))`.
- 20 profiles × 60 complete monthly observations = 1200 values (2018-01 through 2022-12). Values are synthetic nonnegative expense units, rounded to cents.
| Pattern | Profiles | Generation parameters |
|---|---:|---|
| stable | 3 | Base U(650,1900), Normal noise SD 6% of base |
| gradual_upward_trend | 3 | Slope U(5,15) per month, Normal noise SD 7% of base |
| gradual_downward_trend | 3 | Slope U(4,12) per month, Normal noise SD 7%, floor at zero |
| seasonal | 3 | 12-month sine, random phase, amplitude 18–38% of base, noise SD 6% |
| high_variability | 2 | Lognormal log(base), sigma 0.58 |
| occasional_spikes | 2 | Normal noise SD 9%; 8% monthly spike chance, +2–4× base |
| irregular | 2 | Gamma shape 2.1, scale base/2.1 |
| low_intermittent | 2 | 32% active probability; active U(35,320), otherwise zero |

Base amounts are drawn from U(650,1900). Exact generation and NumPy draw ordering are defined in `forecasting_research.py:generate_synthetic_profiles()`.

## Candidate orders and AIC procedure

The four candidates are `ARIMA(0,0,0)`, `ARIMA(1,0,0)`, `ARIMA(0,1,0)`, and `ARIMA(1,0,1)`. At each origin, each candidate is fit only to that origin’s history with stationarity and invertibility enforcement disabled. Reject a fit if the optimizer reports non-convergence, a `ConvergenceWarning` is emitted, AIC is nonfinite, the forecast has an invalid length/nonfinite value, or fitting raises. Among remaining candidates, lowest finite AIC wins; exact ties are resolved lexicographically by `(p,d,q)`. The chosen origin’s forecast is then used for each requested horizon; for early origins a 3-step fit supplies the first-step comparison too.

## Metric aggregation and validation model selection

For each profile and horizon, let `e_i = sum(predicted_i) − sum(actual_i)` for each eligible window. Profile MAE is `mean(|e_i|)` and profile RMSE is `sqrt(mean(e_i²))`. Aggregate metrics are the unweighted arithmetic mean across the 20 profile-level MAEs or RMSEs—not pooled monthly errors. The supplemental `three_month_total` metric is pooled across windows; lead-specific metrics are separate. All methods use the same common windows, requiring all methods to have a full forecast. No windows were dropped in this run.

For each horizon independently, select the global method by the lowest validation mean of per-profile MAE, then validation mean per-profile RMSE; fixed method order is the final tie breaker. Freeze that choice before displaying independent-test metrics. Test-best labels below are descriptive only and did not select the model.

## Aggregate results (synthetic units)

| Horizon | Split | Method | Windows | Profiles | Avg profile MAE | Avg profile RMSE |
|---|---|---|---:|---:|---:|---:|
| 1-month | validation | Last-month baseline | 240 | 20 | 338.3676 | 487.0054 |
| 1-month | validation | Three-month moving average | 240 | 20 | 297.2067 | 396.7115 |
| 1-month | validation | ARIMA | 240 | 20 | 257.2001 | 355.4719 |
| 1-month | test | Last-month baseline | 240 | 20 | 222.9450 | 279.6843 |
| 1-month | test | Three-month moving average | 240 | 20 | 191.9655 | 244.5634 |
| 1-month | test | ARIMA | 240 | 20 | 195.3634 | 241.4230 |
| 3-month overlapping | validation | Last-month baseline | 200 | 20 | 898.1075 | 1200.6627 |
| 3-month overlapping | validation | Three-month moving average | 200 | 20 | 718.5822 | 873.5091 |
| 3-month overlapping | validation | ARIMA | 200 | 20 | 554.0030 | 651.4489 |
| 3-month overlapping | test | Last-month baseline | 200 | 20 | 540.9749 | 676.0070 |
| 3-month overlapping | test | Three-month moving average | 200 | 20 | 437.9173 | 541.1035 |
| 3-month overlapping | test | ARIMA | 200 | 20 | 446.8146 | 513.8146 |
| 3-month non-overlapping | validation | Last-month baseline | 80 | 20 | 879.4670 | 1135.1063 |
| 3-month non-overlapping | validation | Three-month moving average | 80 | 20 | 678.5055 | 846.1931 |
| 3-month non-overlapping | validation | ARIMA | 80 | 20 | 514.8314 | 608.4909 |
| 3-month non-overlapping | test | Last-month baseline | 80 | 20 | 495.7956 | 601.9732 |
| 3-month non-overlapping | test | Three-month moving average | 80 | 20 | 418.3306 | 517.4110 |
| 3-month non-overlapping | test | ARIMA | 80 | 20 | 444.7449 | 503.3863 |

### Validation choice versus independent test

| Horizon | Validation-selected | Validation MAE / RMSE | Test MAE / RMSE for selected method | Test-best (descriptive only) |
|---|---|---:|---:|---|
| 1-month | ARIMA | 257.2001 / 355.4719 | 195.3634 / 241.4230 | Three-month moving average |
| 3-month overlapping | ARIMA | 554.0030 / 651.4489 | 446.8146 / 513.8146 | Three-month moving average |
| 3-month non-overlapping | ARIMA | 514.8314 / 608.4909 | 444.7449 / 503.3863 | Three-month moving average |

ARIMA was selected on validation for all three horizon protocols. On test, the three-month moving-average baseline had lower aggregate MAE in both 3-month protocols. For one-month test MAE, the three-month moving average was lowest (191.9655), ARIMA was next (195.3634), and the last-month baseline was highest (222.9450). This validation/test difference is retained without retuning.

### Pooled three-month-total metrics

| Window protocol | Split | Method | Pooled MAE | Pooled RMSE |
|---|---|---|---:|---:|
| 3-month overlapping | validation | Last-month baseline | 898.1076 | 1961.1126 |
| 3-month overlapping | validation | Three-month moving average | 718.5822 | 1311.1078 |
| 3-month overlapping | validation | ARIMA | 554.0029 | 941.4121 |
| 3-month overlapping | test | Last-month baseline | 540.9750 | 928.3489 |
| 3-month overlapping | test | Three-month moving average | 437.9173 | 693.8293 |
| 3-month overlapping | test | ARIMA | 446.8145 | 618.3098 |
| 3-month non-overlapping | validation | Last-month baseline | 879.4670 | 1962.7277 |
| 3-month non-overlapping | validation | Three-month moving average | 678.5055 | 1234.8563 |
| 3-month non-overlapping | validation | ARIMA | 514.8314 | 867.8909 |
| 3-month non-overlapping | test | Last-month baseline | 495.7956 | 780.7705 |
| 3-month non-overlapping | test | Three-month moving average | 418.3306 | 681.9952 |
| 3-month non-overlapping | test | ARIMA | 444.7449 | 615.9623 |

## Per-profile results

Each cell is `MAE / RMSE`. Values use total errors for the requested horizon.

### 1-month

| Profile | Pattern | Profile validation winner | Last-month validation | Last-month test | Mean-3 validation | Mean-3 test | ARIMA validation | ARIMA test |
|---|---|---|---:|---:|---:|---:|---:|---:|
| synthetic-profile-01 | stable | ARIMA | 110.8917 / 146.0003 | 112.0033 / 152.7709 | 83.5578 / 124.3360 | 114.9303 / 129.1249 | 72.4925 / 86.8548 | 107.5833 / 134.1009 |
| synthetic-profile-02 | stable | Three-month moving average | 92.1892 / 102.4606 | 140.9075 / 146.9504 | 66.3164 / 87.7023 | 93.0614 / 112.0228 | 66.9933 / 82.1623 | 93.5708 / 113.7584 |
| synthetic-profile-03 | stable | ARIMA | 55.1992 / 63.4068 | 51.9100 / 73.7339 | 51.9808 / 59.1237 | 60.3922 / 78.6131 | 44.1225 / 51.0889 | 75.1558 / 81.6860 |
| synthetic-profile-04 | gradual_upward_trend | Three-month moving average | 64.1267 / 79.0360 | 72.6500 / 85.7048 | 49.8381 / 60.4411 | 56.2161 / 67.4006 | 51.5367 / 60.8458 | 72.6500 / 85.7048 |
| synthetic-profile-05 | gradual_upward_trend | ARIMA | 100.4925 / 111.3019 | 97.9425 / 119.6606 | 88.2481 / 107.4014 | 105.2753 / 117.4300 | 74.2092 / 85.3037 | 121.0433 / 142.8730 |
| synthetic-profile-06 | gradual_upward_trend | Three-month moving average | 111.5058 / 154.6079 | 75.8633 / 88.7354 | 92.3183 / 118.4518 | 71.1139 / 86.1488 | 107.9025 / 153.5361 | 85.3617 / 96.4503 |
| synthetic-profile-07 | gradual_downward_trend | Three-month moving average | 78.7225 / 113.7879 | 111.6183 / 122.3760 | 64.5797 / 95.3776 | 92.3089 / 100.1536 | 82.4317 / 102.2236 | 81.4242 / 94.4913 |
| synthetic-profile-08 | gradual_downward_trend | Three-month moving average | 141.3708 / 161.5607 | 86.1925 / 109.5166 | 131.4261 / 152.8124 | 77.7419 / 105.3148 | 135.6617 / 157.0766 | 86.1925 / 109.5166 |
| synthetic-profile-09 | gradual_downward_trend | Three-month moving average | 157.0508 / 197.7419 | 113.7167 / 125.7706 | 151.1117 / 172.0440 | 85.9383 / 110.1851 | 187.2458 / 217.6136 | 121.9925 / 149.4654 |
| synthetic-profile-10 | seasonal | ARIMA | 159.7108 / 191.0992 | 142.7450 / 175.8341 | 212.9472 / 243.1474 | 192.9328 / 229.3454 | 143.7817 / 187.3017 | 144.2417 / 170.2543 |
| synthetic-profile-11 | seasonal | ARIMA | 157.9992 / 173.8112 | 125.2158 / 147.9421 | 206.2681 / 245.6766 | 203.4483 / 235.1071 | 143.6883 / 173.7988 | 114.7758 / 127.4446 |
| synthetic-profile-12 | seasonal | ARIMA | 144.0350 / 172.2195 | 126.2942 / 153.4599 | 242.6028 / 259.0795 | 237.1231 / 255.9556 | 140.2575 / 164.5000 | 105.2192 / 136.3721 |
| synthetic-profile-13 | high_variability | ARIMA | 707.8575 / 807.7928 | 316.2233 / 352.4957 | 493.0869 / 567.3267 | 249.4097 / 334.6236 | 451.4800 / 519.7950 | 316.6217 / 362.0300 |
| synthetic-profile-14 | high_variability | ARIMA | 391.7217 / 467.8879 | 667.4350 / 835.7214 | 398.0747 / 426.7835 | 532.2439 / 650.3859 | 340.4008 / 382.7414 | 461.1075 / 595.3354 |
| synthetic-profile-15 | occasional_spikes | ARIMA | 1604.4258 / 2490.8771 | 132.0142 / 156.5239 | 1304.9586 / 1766.8839 | 92.2939 / 112.1790 | 1056.6842 / 1695.6336 | 371.4225 / 385.3409 |
| synthetic-profile-16 | occasional_spikes | ARIMA | 863.5558 / 1901.2533 | 191.1367 / 221.7346 | 825.4944 / 1547.6403 | 146.1625 / 202.4048 | 706.0192 / 1333.6175 | 267.4617 / 312.5073 |
| synthetic-profile-17 | irregular | ARIMA | 751.4608 / 870.0487 | 919.3208 / 1163.3788 | 554.2847 / 673.0771 | 690.6733 / 939.9607 | 468.5717 / 551.7008 | 675.0092 / 896.1558 |
| synthetic-profile-18 | irregular | ARIMA | 946.2233 / 1311.8701 | 809.8958 / 1119.0417 | 815.4981 / 1057.1787 | 595.2167 / 827.9760 | 744.2225 / 944.3138 | 475.0725 / 645.3377 |
| synthetic-profile-19 | low_intermittent | ARIMA | 79.5950 / 145.1655 | 87.3050 / 122.8777 | 70.7039 / 110.3021 | 86.4844 / 111.6333 | 61.9925 / 91.9676 | 59.3367 / 101.6480 |
| synthetic-profile-20 | low_intermittent | Three-month moving average | 49.2175 / 78.1789 | 78.5092 / 119.4565 | 40.8375 / 59.4446 | 56.3431 / 85.3024 | 64.3075 / 67.3624 | 72.0250 / 87.9864 |

### 3-month overlapping

| Profile | Pattern | Profile validation winner | Last-month validation | Last-month test | Mean-3 validation | Mean-3 test | ARIMA validation | ARIMA test |
|---|---|---|---:|---:|---:|---:|---:|---:|
| synthetic-profile-01 | stable | ARIMA | 313.4380 / 367.3311 | 331.4400 / 427.1268 | 142.7460 / 215.5272 | 235.5090 / 280.9770 | 75.0210 / 97.0214 | 193.5890 / 226.6598 |
| synthetic-profile-02 | stable | ARIMA | 212.6430 / 255.6197 | 273.4940 / 293.3723 | 182.4740 / 216.3068 | 154.2670 / 184.1367 | 147.2630 / 173.8716 | 181.0860 / 205.2848 |
| synthetic-profile-03 | stable | ARIMA | 134.0560 / 160.7513 | 185.6580 / 258.5594 | 104.8660 / 128.2986 | 183.2750 / 239.8823 | 82.9090 / 91.4515 | 174.5850 / 207.9306 |
| synthetic-profile-04 | gradual_upward_trend | Three-month moving average | 105.7830 / 119.5384 | 177.1530 / 214.7325 | 60.2010 / 76.4955 | 81.8470 / 117.9353 | 74.3280 / 93.0567 | 177.1530 / 214.7325 |
| synthetic-profile-05 | gradual_upward_trend | ARIMA | 252.5970 / 298.8995 | 277.2020 / 317.7559 | 265.7870 / 317.9099 | 241.1680 / 267.8651 | 144.6690 / 173.9772 | 378.5550 / 405.4927 |
| synthetic-profile-06 | gradual_upward_trend | Three-month moving average | 299.5110 / 370.2331 | 209.9720 / 262.3261 | 170.0140 / 201.5231 | 207.9520 / 269.4219 | 299.5110 / 370.2331 | 242.3760 / 299.8756 |
| synthetic-profile-07 | gradual_downward_trend | Three-month moving average | 204.0960 / 280.1081 | 277.1970 / 364.0649 | 153.7580 / 167.1752 | 225.1290 / 244.8647 | 218.8940 / 243.4212 | 225.5400 / 276.6410 |
| synthetic-profile-08 | gradual_downward_trend | Three-month moving average | 377.0880 / 466.5054 | 289.2010 / 346.8823 | 334.5140 / 409.0252 | 246.6150 / 297.1152 | 390.3270 / 456.4853 | 289.2010 / 346.8823 |
| synthetic-profile-09 | gradual_downward_trend | Last-month baseline | 366.4950 / 493.4698 | 232.6140 / 282.9499 | 371.3940 / 424.4165 | 206.7370 / 250.4117 | 577.0720 / 622.3221 | 298.9590 / 420.6845 |
| synthetic-profile-10 | seasonal | ARIMA | 606.9070 / 767.5303 | 606.6300 / 704.8577 | 795.2820 / 912.2165 | 679.5930 / 792.7260 | 527.1930 / 573.2537 | 415.4180 / 524.5709 |
| synthetic-profile-11 | seasonal | ARIMA | 653.6740 / 727.1992 | 550.5200 / 649.8229 | 870.9290 / 979.5927 | 781.1950 / 902.0474 | 514.9860 / 595.9100 | 457.8650 / 536.2929 |
| synthetic-profile-12 | seasonal | ARIMA | 604.4980 / 729.3402 | 665.1850 / 741.0766 | 863.7480 / 999.3921 | 882.3980 / 1013.4501 | 566.3340 / 646.2303 | 535.4780 / 623.4076 |
| synthetic-profile-13 | high_variability | ARIMA | 1601.5860 / 1845.3839 | 815.2490 / 989.9054 | 805.9590 / 959.1642 | 757.6200 / 815.7523 | 604.7480 / 710.6460 | 812.6230 / 915.6678 |
| synthetic-profile-14 | high_variability | ARIMA | 973.7340 / 1257.7724 | 1182.8310 / 1523.9492 | 984.1290 / 1087.4848 | 1000.0920 / 1278.2726 | 588.2550 / 738.0822 | 831.2360 / 977.4225 |
| synthetic-profile-15 | occasional_spikes | ARIMA | 4070.6060 / 5623.1718 | 307.5230 / 375.9214 | 2366.1320 / 3068.0487 | 165.8130 / 193.4580 | 2253.4930 / 2474.9487 | 1085.2630 / 1093.0935 |
| synthetic-profile-16 | occasional_spikes | ARIMA | 2925.7860 / 5083.9881 | 516.7080 / 660.5244 | 2853.9640 / 3639.6138 | 333.0240 / 421.2057 | 1775.6210 / 2345.5840 | 726.7870 / 781.0455 |
| synthetic-profile-17 | irregular | ARIMA | 1438.7660 / 1628.3116 | 2173.0100 / 2789.2107 | 869.8000 / 1060.2768 | 1272.8270 / 1625.5501 | 606.6620 / 745.4061 | 1291.8000 / 1419.9442 |
| synthetic-profile-18 | irregular | ARIMA | 2458.1040 / 2999.0986 | 1318.8030 / 1746.0738 | 1863.3760 / 2232.6283 | 754.7510 / 1160.8719 | 1361.0450 / 1569.6749 | 347.8520 / 454.9580 |
| synthetic-profile-19 | low_intermittent | ARIMA | 223.0360 / 362.4896 | 276.2820 / 365.2389 | 222.5260 / 275.4321 | 232.3220 / 289.0178 | 151.8940 / 178.1083 | 151.6270 / 204.4890 |
| synthetic-profile-20 | low_intermittent | Three-month moving average | 139.7470 / 176.5112 | 152.8270 / 205.7880 | 90.0450 / 99.6530 | 116.2110 / 177.1080 | 119.8340 / 129.2938 | 119.2980 / 141.2160 |

### 3-month non-overlapping

| Profile | Pattern | Profile validation winner | Last-month validation | Last-month test | Mean-3 validation | Mean-3 test | ARIMA validation | ARIMA test |
|---|---|---|---:|---:|---:|---:|---:|---:|
| synthetic-profile-01 | stable | ARIMA | 273.4975 / 296.5318 | 326.9200 / 401.5854 | 222.4275 / 297.5858 | 297.4750 / 348.2051 | 101.0350 / 134.5049 | 213.4500 / 253.6907 |
| synthetic-profile-02 | stable | ARIMA | 268.9825 / 323.3508 | 214.5700 / 242.6368 | 222.1850 / 250.2612 | 122.8125 / 137.4391 | 137.4775 / 181.6542 | 130.9050 / 153.7512 |
| synthetic-profile-03 | stable | ARIMA | 178.4050 / 200.7358 | 291.1550 / 355.9035 | 130.7050 / 156.1892 | 246.5775 / 309.6088 | 110.8900 / 114.8617 | 217.9700 / 258.6860 |
| synthetic-profile-04 | gradual_upward_trend | ARIMA | 60.9150 / 80.9844 | 244.4400 / 284.1385 | 77.0450 / 87.4318 | 137.2925 / 174.4088 | 59.7775 / 77.3753 | 244.4400 / 284.1385 |
| synthetic-profile-05 | gradual_upward_trend | ARIMA | 244.8225 / 308.2499 | 337.0900 / 349.2360 | 264.1925 / 321.0089 | 314.7025 / 328.6893 | 136.8225 / 156.6611 | 385.1350 / 421.4130 |
| synthetic-profile-06 | gradual_upward_trend | Last-month baseline | 181.5375 / 230.0873 | 292.2875 / 313.9533 | 182.6200 / 224.7600 | 196.4750 / 271.3315 | 181.5375 / 230.0873 | 259.2350 / 297.7225 |
| synthetic-profile-07 | gradual_downward_trend | Three-month moving average | 292.2300 / 403.6153 | 247.2325 / 365.6347 | 124.4125 / 138.7581 | 174.8050 / 182.1141 | 232.4900 / 248.3860 | 164.7500 / 190.8641 |
| synthetic-profile-08 | gradual_downward_trend | Three-month moving average | 430.1900 / 505.9752 | 301.5275 / 368.5901 | 313.5275 / 337.2506 | 232.1625 / 239.6299 | 430.1900 / 505.9752 | 301.5275 / 368.5901 |
| synthetic-profile-09 | gradual_downward_trend | Three-month moving average | 637.8350 / 718.8636 | 205.9875 / 278.5212 | 434.6775 / 485.3964 | 254.2925 / 264.6994 | 464.2525 / 521.4710 | 205.9875 / 278.5212 |
| synthetic-profile-10 | seasonal | ARIMA | 480.1200 / 598.8613 | 671.8275 / 759.0211 | 777.1325 / 903.9496 | 632.8950 / 815.7568 | 454.9875 / 499.0383 | 429.7975 / 558.9270 |
| synthetic-profile-11 | seasonal | ARIMA | 696.9525 / 800.5404 | 592.4225 / 728.2680 | 774.7775 / 969.8221 | 652.8300 / 878.9212 | 509.2275 / 633.9316 | 462.0600 / 541.2962 |
| synthetic-profile-12 | seasonal | ARIMA | 664.3975 / 800.7330 | 697.0425 / 751.9657 | 749.7850 / 1035.5071 | 718.3875 / 991.3993 | 561.6450 / 726.3350 | 451.6300 / 598.0410 |
| synthetic-profile-13 | high_variability | ARIMA | 1777.7475 / 2109.5924 | 495.3350 / 605.8147 | 877.5625 / 1118.7395 | 843.7750 / 885.7269 | 617.7250 / 795.5542 | 863.5200 / 960.2035 |
| synthetic-profile-14 | high_variability | ARIMA | 633.1500 / 998.3808 | 850.1225 / 966.1568 | 773.6900 / 786.5070 | 785.6600 / 1040.5261 | 536.0575 / 674.8627 | 741.5200 / 809.0866 |
| synthetic-profile-15 | occasional_spikes | Three-month moving average | 2194.3675 / 2887.3425 | 330.4875 / 387.0122 | 2153.9600 / 2882.4104 | 184.0275 / 223.5827 | 2156.7600 / 2302.2381 | 1069.0875 / 1077.9220 |
| synthetic-profile-16 | occasional_spikes | ARIMA | 4703.8600 / 7287.0469 | 308.8400 / 437.9924 | 2365.1700 / 3310.6576 | 108.4200 / 129.3030 | 1447.4950 / 2100.2528 | 726.5975 / 743.9560 |
| synthetic-profile-17 | irregular | ARIMA | 1680.2125 / 1820.3398 | 1784.7725 / 2232.2694 | 1191.1725 / 1421.0211 | 1481.9400 / 1944.7292 | 561.9600 / 629.7138 | 1450.9550 / 1545.7940 |
| synthetic-profile-18 | irregular | ARIMA | 1918.8650 / 1952.4037 | 1299.7675 / 1657.2646 | 1724.2800 / 1939.6180 | 596.5475 / 635.3147 | 1360.6250 / 1385.9985 | 271.0775 / 347.0548 |
| synthetic-profile-19 | low_intermittent | Last-month baseline | 119.3925 / 177.7907 | 192.6625 / 269.9980 | 158.7650 / 194.4487 | 247.7025 / 316.8090 | 123.4475 / 132.8671 | 135.5225 / 187.7352 |
| synthetic-profile-20 | low_intermittent | Three-month moving average | 151.8600 / 200.7006 | 231.4225 / 283.5024 | 52.0225 / 62.5381 | 137.8325 / 230.0252 | 112.2250 / 118.0498 | 169.7300 / 190.3323 |

## ARIMA selected orders

| Split | Selected order frequencies (240 origins) |
|---|---|
| Validation | ARIMA(0, 0, 0)=8, ARIMA(0, 1, 0)=25, ARIMA(1, 0, 0)=7, ARIMA(1, 0, 1)=200 |
| Independent test | ARIMA(0, 1, 0)=41, ARIMA(1, 0, 0)=14, ARIMA(1, 0, 1)=185 |

## Candidate convergence rejections

There were 95 candidate-level rejections across 480 origins (validation: 40; test: 55). In this run all 95 were `ConvergenceWarning` rejections. Candidate failures do not imply an origin failure: every origin retained at least one usable candidate; zero ARIMA origins failed, zero were insufficient-history, zero lacked the dependency, and zero windows were dropped.

| Split | Profile | Pattern | First target month | History through | History length | Rejected order | Reason |
|---|---|---|---|---|---:|---|---|
| validation | synthetic-profile-04 | gradual_upward_trend | 2021-07 | 2021-06 | 42 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-04 | gradual_upward_trend | 2021-09 | 2021-08 | 44 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-04 | gradual_upward_trend | 2021-10 | 2021-09 | 45 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-04 | gradual_upward_trend | 2021-12 | 2021-11 | 47 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-01 | 2020-12 | 36 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-02 | 2021-01 | 37 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-03 | 2021-02 | 38 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-04 | 2021-03 | 39 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-05 | 2021-04 | 40 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-06 | 2021-05 | 41 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-07 | 2021-06 | 42 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-08 | 2021-07 | 43 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-09 | 2021-08 | 44 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-10 | 2021-09 | 45 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-06 | gradual_upward_trend | 2021-11 | 2021-10 | 46 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-07 | gradual_downward_trend | 2021-01 | 2020-12 | 36 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-07 | gradual_downward_trend | 2021-02 | 2021-01 | 37 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-07 | gradual_downward_trend | 2021-04 | 2021-03 | 39 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-07 | gradual_downward_trend | 2021-06 | 2021-05 | 41 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-07 | gradual_downward_trend | 2021-08 | 2021-07 | 43 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-01 | 2020-12 | 36 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-03 | 2021-02 | 38 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-04 | 2021-03 | 39 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-06 | 2021-05 | 41 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-07 | 2021-06 | 42 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-08 | 2021-07 | 43 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-09 | 2021-08 | 44 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-10 | 2021-09 | 45 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-11 | 2021-10 | 46 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-08 | gradual_downward_trend | 2021-12 | 2021-11 | 47 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-09 | gradual_downward_trend | 2021-01 | 2020-12 | 36 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-09 | gradual_downward_trend | 2021-03 | 2021-02 | 38 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-09 | gradual_downward_trend | 2021-05 | 2021-04 | 40 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-09 | gradual_downward_trend | 2021-06 | 2021-05 | 41 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-09 | gradual_downward_trend | 2021-08 | 2021-07 | 43 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-09 | gradual_downward_trend | 2021-09 | 2021-08 | 44 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-09 | gradual_downward_trend | 2021-10 | 2021-09 | 45 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-09 | gradual_downward_trend | 2021-11 | 2021-10 | 46 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-09 | gradual_downward_trend | 2021-12 | 2021-11 | 47 | `(1, 0, 1)` | ConvergenceWarning |
| validation | synthetic-profile-13 | high_variability | 2021-07 | 2021-06 | 42 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-01 | 2021-12 | 48 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-02 | 2022-01 | 49 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-03 | 2022-02 | 50 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-04 | 2022-03 | 51 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-05 | 2022-04 | 52 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-06 | 2022-05 | 53 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-07 | 2022-06 | 54 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-08 | 2022-07 | 55 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-09 | 2022-08 | 56 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-10 | 2022-09 | 57 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-11 | 2022-10 | 58 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-04 | gradual_upward_trend | 2022-12 | 2022-11 | 59 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-05 | gradual_upward_trend | 2022-09 | 2022-08 | 56 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-05 | gradual_upward_trend | 2022-10 | 2022-09 | 57 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-05 | gradual_upward_trend | 2022-11 | 2022-10 | 58 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-05 | gradual_upward_trend | 2022-12 | 2022-11 | 59 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-06 | gradual_upward_trend | 2022-01 | 2021-12 | 48 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-06 | gradual_upward_trend | 2022-03 | 2022-02 | 50 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-06 | gradual_upward_trend | 2022-04 | 2022-03 | 51 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-06 | gradual_upward_trend | 2022-06 | 2022-05 | 53 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-06 | gradual_upward_trend | 2022-07 | 2022-06 | 54 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-06 | gradual_upward_trend | 2022-09 | 2022-08 | 56 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-06 | gradual_upward_trend | 2022-12 | 2022-11 | 59 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-07 | gradual_downward_trend | 2022-01 | 2021-12 | 48 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-07 | gradual_downward_trend | 2022-02 | 2022-01 | 49 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-07 | gradual_downward_trend | 2022-03 | 2022-02 | 50 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-07 | gradual_downward_trend | 2022-05 | 2022-04 | 52 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-07 | gradual_downward_trend | 2022-06 | 2022-05 | 53 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-07 | gradual_downward_trend | 2022-09 | 2022-08 | 56 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-07 | gradual_downward_trend | 2022-10 | 2022-09 | 57 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-07 | gradual_downward_trend | 2022-11 | 2022-10 | 58 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-07 | gradual_downward_trend | 2022-12 | 2022-11 | 59 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-01 | 2021-12 | 48 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-02 | 2022-01 | 49 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-03 | 2022-02 | 50 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-04 | 2022-03 | 51 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-05 | 2022-04 | 52 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-06 | 2022-05 | 53 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-07 | 2022-06 | 54 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-08 | 2022-07 | 55 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-09 | 2022-08 | 56 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-10 | 2022-09 | 57 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-11 | 2022-10 | 58 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-08 | gradual_downward_trend | 2022-12 | 2022-11 | 59 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-01 | 2021-12 | 48 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-02 | 2022-01 | 49 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-03 | 2022-02 | 50 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-04 | 2022-03 | 51 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-05 | 2022-04 | 52 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-06 | 2022-05 | 53 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-07 | 2022-06 | 54 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-08 | 2022-07 | 55 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-09 | 2022-08 | 56 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-10 | 2022-09 | 57 | `(1, 0, 1)` | ConvergenceWarning |
| final_test | synthetic-profile-09 | gradual_downward_trend | 2022-11 | 2022-10 | 58 | `(1, 0, 1)` | ConvergenceWarning |

## Negative forecast clipping

The implementation clips each raw forecast below zero to zero and rounds the stored prediction to cents before metric calculation. A separate diagnostic below uses the same selected fits, actuals, common windows, and aggregation but substitutes returned raw forecasts (rounded to four decimals); this is not a change to the primary experiment. Delta is raw minus clipped.

| Horizon | Split | Selected forecast components clipped | Clipped MAE / RMSE | Raw diagnostic MAE / RMSE | Delta MAE / RMSE |
|---|---|---:|---:|---:|---:|
| 1-month | validation | 10 | 257.2001 / 355.4719 | 257.3143 / 355.4805 | 0.1142 / 0.0086 |
| 1-month | test | 3 | 195.3634 / 241.4230 | 195.3849 / 241.4860 | 0.0215 / 0.0630 |
| 3-month overlapping | validation | 10 | 554.0030 / 651.4489 | 553.6305 / 651.1938 | -0.3725 / -0.2551 |
| 3-month overlapping | test | 3 | 446.8146 / 513.8146 | 446.8592 / 513.8663 | 0.0446 / 0.0517 |
| 3-month non-overlapping | validation | 10 | 514.8314 / 608.4909 | 514.5472 / 608.2400 | -0.2842 / -0.2509 |
| 3-month non-overlapping | test | 3 | 444.7449 / 503.3863 | 444.7245 / 503.3768 | -0.0204 / -0.0095 |

The original split diagnostics report 10 validation and 3 test negative forecast components clipped. A component may participate in multiple overlapping 3-month windows; the table’s clipped-component count is the split-level selected forecast count, while each horizon’s metric effect reflects its own eligible windows.

## Limitations and threats to validity

- Synthetic generator families are limited and known; results do not establish real-world performance.
- Only 20 profiles are used and macro-averaging weights each equally regardless of spending scale.
- Histories are complete and regular. Missing months, statement gaps, refunds, currency changes, inflation, transfers, and behavior drift are not modeled.
- AIC selection over a small candidate set at each origin can be unstable on short histories. Global method selection is validation-dependent, so validation scores are selection statistics, not independent confirmation.
- Overlapping 3-month windows are dependent; the non-overlapping check has only four windows per profile/split.
- RMSE emphasizes large errors. Profile-macro and pooled metrics answer different questions and should not be interchanged.
- Optimizer outcomes can vary by statsmodels and numerical-library versions; this report records versions but does not claim bitwise portability.
- Clipping enforces a nonnegative expense domain but changes error asymmetrically; raw metrics are diagnostic only.
- All candidate failures are disclosed above. ARIMA remains a research candidate; production forecasting was not modified.

## Reproduction

From the UX worktree with the existing research dependencies installed:

```powershell
.\.venv-ux\Scripts\python.exe -c "import forecasting_research as r; x=r.evaluate_synthetic_forecasting(); print(x['dataset_seed'], x['fit_diagnostics'])"
.\.venv-ux\Scripts\python.exe -m pytest -q test/test_forecasting_research.py
```

No PostgreSQL configuration is needed. The evaluator uses synthetic profiles only; focused tests use synthetic data/mocks. Numerical convergence diagnostics are tied to the installed runtime versions recorded above.

## Source references

- `forecasting_research.py` — generator, candidate fitting, origin-local AIC, clipping, splits, metrics and selection.
- `test/test_forecasting_research.py` — focused research evaluator tests.
