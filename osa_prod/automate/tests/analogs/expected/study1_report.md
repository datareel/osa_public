# Setup analogs study STAMP

Fit history from 2026-11-12, test days 2026-11-17, 2026-11-18, 2026-11-19, 2026-11-20; 2400 queries against 6746 corpus rows (earlier days only), k = 20, pair t5_s3, vector v2.

Read it this way: auc 0.5 = no better than a coin, spearman 0 = no ordering; "random" is the control and should show neither. "context" is what plain features give; the gap from "context" to "full" is what the chart shape adds.

## all (2400 queries; base ev -0.0317%, win 0.2959, fade 0.4388)

| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |
|---|---|---|---|---|---|---|---|
| full | 0.1008 | 0.5454 | 0.5733 | 0.8237 | 0.4877 | 0.6167 | 0.5272 / 0.3738 |
| context | 0.0165 | 0.5048 | 0.5194 | 0.2409 | 0.1165 | 0.5397 | 0.4899 / 0.407 |
| random | -0.0164 | 0.4802 | 0.504 | -0.0033 | -0.0059 | 0.5073 | 0.4651 / 0.4366 |

## pre (452 queries; base ev -0.115%, win 0.3606, fade 0.5111)

| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |
|---|---|---|---|---|---|---|---|
| full | 0.1386 | 0.5828 | 0.57 | 1.0549 | 0.5165 | 0.5851 | 0.5143 / 0.5 |
| context | 0.1407 | 0.5841 | 0.5591 | 1.7582 | 0.8681 | 0.5908 | 0.5938 / 0.4074 |
| random | 0.012 | 0.5071 | 0.5182 | 0.1758 | -0.0989 | 0.5149 | 0.5278 / 0.4783 |

## regular (1591 queries; base ev 0.0435%, win 0.303, fade 0.4425)

| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |
|---|---|---|---|---|---|---|---|
| full | 0.0687 | 0.4956 | 0.5805 | 0.6969 | 0.5629 | 0.6256 | 0.5309 / 0.3179 |
| context | -0.058 | 0.4414 | 0.5004 | -0.4843 | -0.2186 | 0.5169 | 0.4444 / 0.4032 |
| random | -0.0247 | 0.4775 | 0.4973 | -0.0213 | 0.097 | 0.5017 | 0.436 / 0.4184 |

## post (357 queries; base ev -0.2617%, win 0.1821, fade 0.3305)

| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |
|---|---|---|---|---|---|---|---|
| full | 0.1958 | 0.7198 | 0.5452 | 1.0964 | 0.1161 | 0.6172 | 0.5273 / 0.463 |
| context | 0.1915 | 0.6869 | 0.554 | 1.5515 | 0.6583 | 0.5766 | 0.5614 / 0.4231 |
| random | -0.0157 | 0.4582 | 0.5161 | -0.1499 | -0.347 | 0.5227 | 0.5152 / 0.4651 |

## Quintiles (full vector, regular session)

| quintile | n | predicted ev | realized ev | win | faded |
|---|---|---|---|---|---|
| 1 | 319 | -1.3736 | -0.1339 | 0.326 | 0.4859 |
| 2 | 318 | -0.5048 | -0.0663 | 0.3019 | 0.456 |
| 3 | 318 | 0.0095 | -0.1798 | 0.2862 | 0.4434 |
| 4 | 318 | 0.6543 | 0.0351 | 0.2893 | 0.456 |
| 5 | 318 | 1.9512 | 0.5629 | 0.3113 | 0.3711 |

