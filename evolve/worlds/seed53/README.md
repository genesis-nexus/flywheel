# seed 53 world files

Each file is a complete `evolve/targets/world.py`. To replay one, copy it there as `world.py`; its sha256 is the world hash recorded in that run's ledger.

- `a8f60bc5-plain.py`, sha256 a8f60bc5..., the plain world: model 1199.7 against rules 1258.3. Published panels 3 and 5, "Plain run".
- `04be3a69-promotions.py`, sha256 04be3a69..., promotions only: model 1191.3. Published panel 5, "Promotions only".
- `2574b1c6-five-band-forced.py`, sha256 2574b1c6..., five-band forced curve: model 1141.1. Published panel 5, "Five-band curve", and panel 6.
- `2de37fc4-quota-off-confounded.py`, sha256 2de37fc4..., quota off: model 1141.8, but confounded, because its brief still described the forced curve the world was not running, so it is not a clean quota test. In no panel.
- `aae9be2c-quota-off-fixed-brief.py`, sha256 aae9be2c..., the same world with the rating brief made conditional on RATING_FORCED so a quota-off world describes its own curve. Not run yet. In no panel.

All five ran at seed 53, 104 weeks, 8 firms, gpt-6.3-astra at high effort, and each ledger records the matching world hash.
