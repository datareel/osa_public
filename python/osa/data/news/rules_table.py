# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""rules_table: the rating rules, the catalyst tags and the rule guards, as data (the stock project's rating rule
table). Rules in order: the first that matches (and passes its guard) rates the item."""

RULES = [
    ('down_little', 'law firm ad', r"""investors? (?:who|with) (?:lost|losses)|class action (?:lawsuit )?(?:filed|deadline|reminder)|shareholder alert|investor alert|securities fraud (?:class action|lawsuit)|(?:rosen|pomerantz|levi & korsinsky|bragar|faruqi|glancy|schall|bronstein) law""", 0.3),
    ('dumped', 'fraud / charges', r"""(?<!anti-)(?<!anti )\bfraud\b(?! (?:class action|lawsuit|investigation by law))(?![- ](?:detection|prevention|protection|risk|management|analytics|solutions?|platform|tools?|awareness|controls?|monitoring|fighting|and (?:collusion|risk|abuse|compliance|scam)))|charged by the sec|sec charges|indicted|ponzi|accounting irregularit|short seller report|halted by the sec""", 0.8),
    ('dumped', 'bankruptcy', r"""chapter 11|chapter 7|files? for bankruptcy|bankruptcy protection|item 1\.03|voluntary petition|\b8-K\b[^:]{0,80}:[^.]{0,60}\bbankruptcy\b""", 0.9),
    ('dumped', 'FDA rejection', r"""fda (?:rejects|declines to approve)|refus\w* to file|not approvable""", 0.8),
    ('dumped', 'auditor resigns', r"""auditor (?:resign|quit)""", 0.7),
    ('down_lot', 'restatement / non-reliance', r"""restatement|restate[sd]? (?:its |the |previously )|non-reliance|item 4\.02""", 0.6),
    ('dumped', 'late filing', r"""delays? (?:its )?annual (?:report|20-F|10-K)|\bNT 10-K\b|\bNT 20-F\b|notification of late filing|audit (?:remains )?incomplete|late filing""", 0.7),
    ('down_lot', 'authorized share increase', r"""(?:increase|boosts?|raises?) (?:in )?(?:its )?(?:authorized|share) (?:share )?capital|authorized (?:share|capital) increase|share capital increase|increase (?:the number of )?authorized shares""", 0.7),
    ('down_lot', 'ATM program', r"""at-the-market (?:offering|program|facility)|\bATM (?:offering|program|share sales|facility|equity)""", 0.7),
    ('down_lot', 'reverse split approval', r"""approv\w* (?:an? |the )?(?:\d+-for-\d+ )?reverse (?:stock |share )?split""", 0.7),
    ('down_lot', 'deal called off', r"""\bend(?:s|ed|ing)? (?!(?:higher|lower|up|down|flat|mixed|sharply|slightly|the day|the session)\b)(?:[\w&-]+[ -]){0,2}(?:merger|deal|acquisition|takeover|buyout|combination|tie-up|talks|negotiations|discussions)\b(?! (?:drought|streak|slump))|(?:call(?:s|ed|ing)? off|terminat\w*|scrap(?:s|ped|ping)?|abandon\w*|walk(?:s|ed)? away from|pull(?:s|ed)? out of|withdraw\w*|break(?:s)? off|failed)\b[^.;]{0,40}\b(?:merger|deal|acquisition|takeover|buyout|combination|tie-up|talks|negotiations|discussions)\b(?! (?:drought|streak|slump))|\b(?:merger|deal|acquisition|takeover|buyout|combination|tie-up|talks|negotiations|discussions)\b[^.;]{0,40}\b(?:called off|collapse[sd]?|fall(?:s)? apart|fell apart|falls? through|fell through|terminated|scrapped|abandoned|end(?:s|ed)? without|break(?:s)? down|broke down|implode[sd]?)\b""", 0.6),
    ('explode', 'buyout', r"""to be acquired|agrees? to be (?:acquired|bought)|definitive (?:merger )?agreement to be acquired|take(?:s)? private|(?:to )?go(?:es|ing)? private|all-cash (?:deal|offer)|tender offer for all|buyout offer|per share in cash""", 0.8),
    ('down_lot', 'FDA CRL', r"""complete response letter|\bcrl\b""", 0.8),
    ('up_little', 'FDA filing / designation', r"""\bIND\b[^.;]{0,40}(?:clear\w*|accept\w*|approv\w*|submi\w*|filing|application)|(?:clear\w*|accept\w*|approv\w*|submi\w*|fil\w*) (?:of |an |the |its )*\bIND\b|(?:approv\w*|clearance|go-ahead) to (?:begin|start|initiate|commence|proceed|resume) (?:\w+ ){0,3}(?:trial|study|studies|dosing)""", 0.4),
    ('explode', 'FDA approval', r"""\bfda (?:has )?approv(?:es|ed)\b|approved by the (?:u\.s\. )?(?:fda|food and drug)|\b(?:fda|ema|european commission|ec|health canada|mhra|pmda|nmpa) (?:has )?(?:grants?|granted|issues?|issued) (?:\w+ ){0,2}(?:approval|clearance|marketing authori[sz]ation|emergency use authori[sz]ation)|\b(?:receives?|received|wins?|won|secures?|secured|obtains?|obtained|gains?|gained|granted|announces?) (?:u\.s\. |us |the )?(?:fda|ema|ec|eu|european commission|health canada|mhra|regulatory) (?:\w+ ){0,2}(?:approval|clearance|marketing authori[sz]ation|emergency use authori[sz]ation|\beua\b)|cleared by the (?:u\.s\. )?fda|\bfda clears\b|(?:chmp|committee for medicinal products)[^.;]{0,40}positive opinion|positive (?:chmp )?opinion from (?:the )?chmp|positive chmp opinion""", 0.8),
    ('up_little', 'FDA filing / designation', r"""\b(?:seeks?|seeking|sought|submits?|submitted|submitting|submissions?|files?|filed|filing|plans? to (?:submit|file|seek)|to (?:submit|file|seek|apply)|appl(?:y|ies|ied)|applications?|requests?|requested|prepar\w* (?:to|for))\b[^.;]{0,60}\b(?:fda|ema|approval|clearance|authori[sz]ation|\bnda\b|\bbla\b|\banda\b|\bmaa\b|510\(k\)|de novo|pma)|\b(?:nda|bla|snda|sbla|maa|510\(k\)|pma)\b[^.;]{0,40}\b(?:submi\w*|fil\w*|application|accepted|acceptance|review)|accept\w* (?:for|of) (?:\w+ ){0,3}(?:priority )?(?:review|filing)|priority review|\bpdufa\b|(?:type [abc]|end-of-phase \d|pre-(?:nda|bla|ind|submission)) meeting|meeting with the fda|fda meeting|regulatory (?:pathway|path)|(?:approval|registrational) pathway|(?:alignment|aligns?|aligned|agreement) with (?:the )?fda|fda (?:alignment|agreement|feedback|guidance)|fast[- ]track|orphan (?:drug )?(?:designation|status)|breakthrough (?:therapy |device )?designation|rare pediatric disease|\brmat\b|qidp|\bspa\b|special protocol assessment""", 0.4),
    ('explode', 'FDA approval', r"""\bfda (?:full |accelerated |traditional |conditional )?approval\b|accelerated approval|510\(k\) clearance|fda clearance|\bde novo (?:clearance|authori[sz]ation)|emergency use authori[sz]ation|\beua\b|(?:ema|ec|european commission) approval|marketing authori[sz]ation""", 0.8),
    ('explode', 'short squeeze', r"""short squeeze(?! (?:potential|candidates?|stocks?|watch|list))""", 0.5),
    ('down_lot', 'offering', r"""(?:prices?|pricing of|announces?|proposed|upsized?) (?:an? )?(?:\$[\d.,]+ (?:million|billion) )?(?:public |registered direct |underwritten |private placement |at-the-market |atm )?offering|registered direct|private placement|at-the-market|\b424b[1345]\b|\bs-1\b|\bs-3\b|shelf registration|warrant (?:inducement|exercise)|dilut""", 0.7),
    ('down_lot', 'guidance cut', r"""(?:cuts?|lowers?|slashes|withdraws|suspends?) (?:its |full[- ]year |fy\d* |annual )?(?:guidance|outlook|forecast)|dividend (?:cut|suspended|eliminated)|suspends? (?:its )?dividend""", 0.7),
    ('down_lot', 'trial failure', r"""(?:fail(?:s|ed)?|miss(?:es|ed)?) (?:to meet )?(?:its |the )?primary endpoint|trial (?:fail|halted|stopped)|complete response letter|\bcrl\b|clinical hold""", 0.8),
    ('up_little', 'regains compliance', r"""regain(?:s|ed)? compliance""", 0.6),
    ('down_lot', 'delisting / going concern', r"""delisting|delist|going concern|nasdaq (?:deficiency|notice)|minimum bid price|reverse (?:stock )?split|item 3\.01|default on|missed (?:interest|debt) payment""", 0.7),
    ('down_lot', 'plunge', r"""\b(?:plunges?|plummets?|crash(?:es)?|tanks?|craters?|(?:sinks?|sank|falls?|fell|drops?|dropped|down|slides?|slid|tumbles?|tumbled) (?:[3-9]\d|\d{3})%)""", 0.6),
    ('up_lot', 'beat and raise', r"""(?:beats?|tops?|exceeds?).{0,60}(?:raises?|lifts?|boosts?) (?:its |full[- ]year |fy\d* )?(?:guidance|outlook|forecast)|(?:raises?|lifts?|boosts?) (?:its |full[- ]year |fy\d* |annual )?(?:guidance|outlook|forecast)""", 0.7),
    ('up_lot', 'pivotal data', r"""(?:positive|met|meets|achieved?) (?:the )?(?:topline|top-line|phase 3|pivotal|primary endpoint)|statistically significant""", 0.7),
    ('up_lot', 'upgrade', r"""upgrade[sd]?\b.{0,40}?\b(?:to )?(?:buy|outperform|overweight|strong buy)\b|double upgrade""", 0.6),
    ('up_lot', 'big deal', r"""(?:wins?|awarded|secures?|lands?|receives?|signs?) (?:an? )?(?:\$[\d.,]+ ?(?:billion|bn)|multi-?billion)|(?:\$[\d.,]+ ?(?:billion|bn)|multi-?billion) (?:contract|order|award|deal with)|largest (?:ever )?(?:order|contract)|(?:contract|order|award|agreement|partnership|collaboration) (?:with|from) (?:the )?(?:u\.s\.|department of|dod|nvidia|apple|microsoft|amazon|google|alphabet|meta|tesla|openai|anthropic|pfizer|novartis|merck|lilly|nasa|army|navy|air force)""", 0.6),
    ('up_lot', 'surge', r"""\b(?:soars?|skyrockets?|surges?|rockets?|explodes?|(?:stock|shares) (?:doubles?|triples?)|(?:jumps?|rises?|gains?|up) (?:[3-9]\d|\d{3})%)""", 0.5),
    ('up_lot', 'uplisting / index add', r"""uplist|(?:join|added to|inclusion in) (?:the )?s&p (?:500|midcap|smallcap)""", 0.6),
    ('down_little', 'downgrade', r"""downgrade|cut to (?:sell|underperform|neutral|hold)|lowers? (?:its )?price target|price target (?:cut|lowered)""", 0.6),
    ('down_little', 'miss', r"""miss(?:es|ed)? (?:estimates|expectations|consensus|on)|(?:revenue|sales|earnings|eps) (?:miss|decline|falls?)|(?:wider|bigger) (?:than expected )?loss|weak (?:guidance|outlook|results)""", 0.6),
    ('down_little', 'lawsuit / probe', r"""lawsuit|sued|subpoena|probe|investigation|recall|warning letter|data breach|cyberattack""", 0.5),
    ('down_little', 'executive leaves', r"""(?:ceo|cfo|chief \w+ officer|president) (?:resigns?|steps down|departs?|to leave|exits?|fired|ousted)""", 0.5),
    ('up_little', 'beat', r"""(?:beats?|tops?|exceeds?|surpass(?:es)?) (?:estimates|expectations|consensus|forecasts?|views?)|record (?:revenue|sales|quarter)""", 0.6),
    ('up_little', 'price target raised', r"""(?:raises?|lifts?|boosts?) (?:its )?price target|price target (?:raised|increased|hiked)|initiat\w* (?:at|with) (?:buy|outperform|overweight)""", 0.6),
    ('up_little', 'buyback / dividend', r"""buyback|repurchase|(?:raises?|increases?|hikes?) (?:its )?(?:quarterly )?dividend|special dividend""", 0.5),
    ('up_little', 'contract / launch', r"""contract|order|award|launch|partnership|collaborat|agreement|unveil|expands?|approval|wins?""", 0.4),
]
TAGS = [
    ('Earnings', r"""earnings|quarter|q[1-4]\b|revenue|eps|results|profit"""),
    ('Guidance', r"""guidance|outlook|forecast|raises|lowers|cuts"""),
    ('Analyst', r"""upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating"""),
    ('M&A', r"""acqui|merger|buyout|takeover|deal to buy|to be bought"""),
    ('Regulatory', r"""fda|sec\b|approval|antitrust|regulator|probe|investigation|ftc|doj"""),
    ('Legal', r"""lawsuit|sues|settle|court|verdict"""),
    ('Capital', r"""offering|buyback|repurchase|dividend|split|debt|notes due"""),
    ('Product', r"""launch|unveil|release|partnership|contract|order"""),
    ('Management', r"""\bceo\b|\bcfo\b|resign|appoint|steps down|executive"""),
    ('Short squeeze', r"""short squeeze|short sellers?|short interest|squeez"""),
    ('Offering', r"""offering|private placement|registered direct|at-the-market|\batm\b|424b|\bs-1\b|\bs-3\b|warrants?"""),
    ('13D', r"""13d|13g|activist|stake in|beneficial owner"""),
    ('Halt', r"""\bhalt|trading pause|luld|resum(?:e|ption) of trading"""),
]
TIMEFRAME = r"""year[- ]to[- ]date|\bytd\b|this year|so far (?:this|in)\b|since (?:the start|its (?:ipo|debut|peak|high|low)|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b)|(?:over|in) the (?:past|last) (?:\w+ )?(?:weeks?|months?|years?|quarters?)|(?:this|last) (?:month|quarter)|\bin 20\d\d\b|52[- ]week|all[- ]time|from (?:its|the) (?:peak|high|record)|\b(?:this|last|past|previous|prior) (?:\w+ ){0,2}(?:days|sessions|weeks?|months?|quarters?|years?)\b|\b(?:week|month|quarter)[- ]to[- ]date|\b[wmq]td\b|\bin (?:the )?(?:\d+|two|three|four|five|six|seven|eight|nine|ten|twelve) (?:days|sessions|weeks|months|years)\b|\bsince\b(?! (?:the |this |its )?(?:open|opening|bell|morning|premarket|pre-market)\b)|from (?:its|their|the) (?:\w+ )?(?:peak|high|highs|record|top)\b|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day['’]s\b"""
CLINICAL = r"""\bphase\b|clinical|patients?|endpoint|\bfda\b|\bdrugs?\b|therap|dosing|enrol|placebo|\bstudy\b|biotech|pharma|oncology|vaccine|cancer"""
TODAY = r"""\btoday\b|\btonight\b|this (?:morning|afternoon)|\bintraday\b|\bpre-?market\b|after[- ]hours|\bmidday\b|at the (?:open|opening bell)|\bon (?:mon|tues|wednes|thurs|fri)day\b"""
TRIAL_STRONG = r"""(?:fail(?:s|ed)?|miss(?:es|ed)?) (?:to meet )?(?:its |the )?primary endpoint|complete response letter|\bcrl\b|clinical hold"""
GOOD = r"""\b(?:beat|beats|record|growth|gain|gains|rise|rises|rally|rallies|jump|jumps|higher|strong|upgrade|raise|raises|soar|surge|positive|profit|win|wins|bull|bullish|outperform|buy)\b"""
BAD = r"""\b(?:miss|misses|loss|losses|fall|falls|drop|drops|decline|declines|lower|weak|downgrade|cut|cuts|sink|sinks|slump|plunge|negative|bear|bearish|underperform|sell|concern|concerns|risk|warning)\b"""
HALT_RULES = [
    ('H10', 'dumped', 'SEC trading suspension', 0.8),
    ('H4', 'down_lot', 'non-compliance halt', 0.7),
    ('H9', 'down_lot', 'not current in filings', 0.7),
    ('H11', 'down_lot', 'regulatory concern halt', 0.7),
    ('T12', 'down_lot', 'more information requested', 0.6),
]
