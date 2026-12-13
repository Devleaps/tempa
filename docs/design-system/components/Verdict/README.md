# Verdict

The policy outcome, stamped in wide Archivo and coloured by heat: DENY, ASK, GUIDANCE, ALLOW, DEFER.

- Large: `tp-verdict` plus one of `tp-v-deny`, `tp-v-ask`, `tp-v-guidance`, `tp-v-allow`, `tp-v-defer`. Use past or imperative stamps on the site ("DENIED", "ASK FIRST", "GUIDED", "ALLOWED").
- Small, in feeds and tables: `tp-verdict-tag` with the same colour class, showing the plain word (DENY, ASK...).
- Always show the word; colour alone never carries the meaning.
- Order is fixed by heat whenever verdicts are listed: deny, ask, guidance, allow, defer. The strictest one wins.
- Red theme: `verdict-deny` equals the accent, so do not place a primary button right next to a DENY stamp.
