# Setup analogs study STAMP

Fit history from 2026-11-12, test days 2026-11-16, 2026-11-17, 2026-11-18, 2026-11-19, 2026-11-20; 4937 queries against 6746 corpus rows (earlier days only), k = 50, pair t3_s3, vector v2.

Read it this way: auc 0.5 = no better than a coin, spearman 0 = no ordering; "random" is the control and should show neither. "context" is what plain features give; the gap from "context" to "full" is what the chart shape adds.

## all (4937 queries; base ev -0.0917%, win 0.4266, fade 0.4531)

| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |
|---|---|---|---|---|---|---|---|
| full | 0.0566 | 0.5264 | 0.5389 | 0.3452 | -0.0023 | 0.5828 | 0.5357 / 0.4261 |
| context | -0.0492 | 0.4538 | 0.4924 | -0.469 | -0.3145 | 0.5341 | 0.5226 / 0.4431 |
| random | -0.022 | 0.4842 | 0.4926 | -0.2469 | -0.1515 | 0.4862 | 0.4757 / 0.499 |

## pre (939 queries; base ev -0.2204%, win 0.4633, fade 0.5367)

| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |
|---|---|---|---|---|---|---|---|
| full | 0.0644 | 0.5373 | 0.5373 | 0.2553 | -0.2234 | 0.5061 | 0.5248 / 0.5918 |
| context | 0.0269 | 0.5155 | 0.5155 | 0.2234 | -0.1915 | 0.5123 | 0.5743 / 0.5408 |
| random | 0.0223 | 0.5129 | 0.5129 | 0.0957 | -0.1596 | 0.5218 | 0.5652 / 0.5476 |

## regular (3223 queries; base ev -0.1338%, win 0.4198, fade 0.4614)

| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |
|---|---|---|---|---|---|---|---|
| full | 0.0366 | 0.5048 | 0.5449 | 0.2492 | -0.0469 | 0.6166 | 0.5646 / 0.3837 |
| context | -0.093 | 0.4095 | 0.49 | -0.8131 | -0.5582 | 0.5606 | 0.5464 / 0.4074 |
| random | -0.0382 | 0.4757 | 0.4855 | -0.3584 | -0.2407 | 0.4869 | 0.4743 / 0.4887 |

## post (775 queries; base ev 0.2396%, win 0.4103, fade 0.3174)

| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |
|---|---|---|---|---|---|---|---|
| full | 0.1305 | 0.6031 | 0.516 | 0.8536 | 0.4513 | 0.5352 | 0.4286 / 0.4018 |
| context | 0.0408 | 0.5631 | 0.4746 | 0.1228 | 0.5498 | 0.45 | 0.3613 / 0.4732 |
| random | -0.0081 | 0.4848 | 0.4975 | -0.1986 | 0.2292 | 0.4401 | 0.3732 / 0.4831 |

## Quintiles (full vector, regular session)

| quintile | n | predicted ev | realized ev | win | faded |
|---|---|---|---|---|---|
| 1 | 645 | -0.9211 | -0.2961 | 0.4217 | 0.5132 |
| 2 | 644 | -0.3585 | -0.3291 | 0.3913 | 0.486 |
| 3 | 645 | 0.0423 | 0.0192 | 0.4527 | 0.4372 |
| 4 | 644 | 0.4753 | -0.0162 | 0.4224 | 0.4317 |
| 5 | 645 | 1.2594 | -0.0469 | 0.4109 | 0.4388 |

