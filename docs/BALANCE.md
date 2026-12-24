# The balance: what is charged, how credit is added and what happens when it runs out

**This product is prepaid.** The user deposits money, each query deducts what it cost plus a margin, and
when the balance reaches zero the service stops until they top up. The only things the operator does by
hand are five lines in `.env` and one command per top-up.

## 1. How money is stored

The unit is the **integer micro-dollar** (US$ 1 = 1,000,000 micros). A query costs around US$ 0.002: in
cents it would round to zero, and floating point would lose accuracy. Rounding only happens when
DISPLAYING.

Each query that spends tokens writes a **sealed charge** in the `movimiento` table: the amount AND the
numeric breakdown used to compute it (tokens per stage, the rates applied and the margin). Prices change,
and recomputing an old charge with today's prices would rewrite history.

The **balance is not stored anywhere**: it is the sum of the ledger (`SUM(monto_micros)` for that account),
so it can never disagree with it. The ledger is append-only: a row is never corrected, another one is
written.

## 2. The five lines in `.env`, and where to confirm the prices

```
PRICE_WRITER_INPUT_USD_MILLION=0.20
PRICE_WRITER_OUTPUT_USD_MILLION=1.20
PRICE_JUDGE_INPUT_USD_MILLION=0.40
PRICE_JUDGE_OUTPUT_USD_MILLION=1.60
MARGIN_OVER_LLM=3.5
```

They are **dollars per million tokens**, per ROLE and not per model. The split is fixed and not
configurable: the writer does `redactar`, and the judge does `expandir`, `juzgar` and `reformular`
(`src/leyes_pe/api/prices.py::ROLE_BY_STAGE`).

The four prices above come from the OpenAI website on **2026-08-19**, for the two models set in
`.env.example`: writer `gpt-5.6-luna` 0.20/1.20 and judge `gpt-4.1-mini` 0.40/1.60.

> **Confirm them at <https://openai.com/api/pricing> before charging anyone**, and again every time you
> change models. The program does not fetch prices from the provider. What has already been charged is
> **not recomputed**, because each charge keeps its own breakdown.

The **margin** multiplies the provider's cost. A margin below 1 means selling below cost, and it is
allowed: it is the operator's decision (a promotion, for example).

**All five are checked at STARTUP**, so a typo in `.env` stops the server from starting instead of losing
a transaction halfway through a query. It rejects a value that is not a number, a zero, a negative, and
one finer than the resolution a charge is stored with (one micro per million for prices, one thousandth
for the margin).

**There is ANOTHER price table in the tree**: `llm/openai.py::PRICES` is what the HOUSE pays, used in the
cost report of `eval/`. This one is what the USER is charged. They are kept apart on purpose: joining them
would tie the selling price to one provider's catalogue.

## 3. Depositing

```
leyes deposito --email quien@paga.com --monto-usd 10
```

It prints a single line:

```
Depositado US$ +10,000000 a quien@paga.com — saldo: US$ 12,34
```

The first figure is the ledger entry, exact to the micro and with its sign, as it will appear in the
user's panel. The second is the resulting balance, rounded to cents.

Before running it:

- **The payment happens OUTSIDE the system.** The user pays by Yape (a Peruvian mobile payment app) or
  bank transfer and the operator credits it here. This command is the only way credit comes in.
- **It is an operator command, not a route**, like `leyes ingerir` and `leyes sesion-local`.
- **It does not create accounts.** Depositing to an address that does not exist is a typo, so the command
  stops. The account is created by signing in with Google, or with `leyes sesion-local`.
- **If two accounts share the address, it also stops** and prints both ids. The balance belongs to an
  ACCOUNT, not to an email address; `usuario` has no unique constraint on `email` on purpose, because
  Workspace reassigns addresses.
- **Decimal point, not comma** (`12.50`, not `12,50`), at most six decimals, and between 0 and
  **US$ 1,000**. A top-up is about US$ 10, so a larger amount is more likely an extra zero. To credit more,
  run the command twice.

**A refund is written as a corrective deposit** with this same command. There is no way to delete an entry
or write a negative one here, because the ledger is append-only.

## 4. Reading a charge from the inside

The user sees the mode and tokens of a charge in their panel (§6). The operator can also see the **sealed
breakdown**, which no route returns:

```sql
SELECT id, creado_en, monto_micros, registro_consulta_id, detalle
FROM movimiento
WHERE tipo = 'cargo' AND usuario_id = 7
ORDER BY creado_en DESC, id DESC
LIMIT 10;
```

The `detalle` of a charge has one entry per stage that spent tokens, plus the margin:

```json
{
  "juzgar":     {"tokens_entrada": 124,   "tokens_salida": 4,
                 "precio_entrada_micros_millon": 400000, "precio_salida_micros_millon": 1600000},
  "redactar":   {"tokens_entrada": 1530,  "tokens_salida": 38,
                 "precio_entrada_micros_millon": 200000, "precio_salida_micros_millon": 1200000},
  "reformular": {"tokens_entrada": 145,   "tokens_salida": 24,
                 "precio_entrada_micros_millon": 400000, "precio_salida_micros_millon": 1600000},
  "margen_milesimas": 3500
}
```

**Everything is an INTEGER and the unit is in the name**, so the breakdown can be read years later without
today's configuration: prices in **micros per million** tokens (0.20 US$/million = `200000`) and the margin
in **thousandths** (3.5 = `3500`).

**The amount can be recomputed from the breakdown alone.** With the example above:

```
juzgar      124 × 400,000  +   4 × 1,600,000  =    56,000,000
redactar  1,530 × 200,000  +  38 × 1,200,000  =   351,600,000
reformular  145 × 400,000  +  24 × 1,600,000  =    96,400,000
                                         sum  =   504,000,000  (micros × tokens/million)
                             ÷ 1,000,000      =       504      micros of raw cost
                             × 3,500 / 1,000  =     1,764      micros charged
```

That is **US$ 0.001764**, or about 5,669 queries of that size per US$ 10. The amount is rounded up (`ceil`)
**once, at the end**: the house never undercharges because of rounding, and the bias is at most 1 micro
(US$ 0.000001) per query.

Two cases correctly **leave no row in the ledger**:

- **The query that did not call the model** (asking for a repealed article is answered without any model):
  zero tokens, zero cost.
- **The query that was cut off or crashed**: no turn, no receipt and no charge. The house absorbs what was
  already spent at the provider, so nobody is billed for something they never saw.

## 5. What it really costs, measured

| Query | Tokens | Charged |
|---|---|---|
| Exact citation, first in the conversation | 927/50 | **941** micros |
| Exact citation, first in the conversation | 929/52 | **952** micros |
| Exact citation with rewriting (the example in §4; computed, not charged) | 1,799/66 | **1,764** micros |
| Follow-up question that the classifier sends down the `natural` path | 2,695/228 | **3,752** micros |
| Follow-up question that the classifier sends down the `natural` path | 2,864/268 | **4,163** micros |

So a query costs **between one and four tenths of a cent**. What makes the difference is not the length of
the question but the PATH: the one that expands terms and retrieves more articles costs four times as much
as an exact citation. Ten dollars buy roughly **2,400 to 10,600 queries**.

The same question costs the same each time (927/50 and 941 micros, identical in two separate runs). A
follow-up question does not, because the judge does not rewrite it the same way twice, and the path depends
on the rewriting.

## 6. What the user sees

- **The balance, always visible**, under their email at the bottom of the sidebar. Expanding it shows the
  ledger: the last 50 movements, newest first, each charge expandable to its mode and tokens.
- **The balance chip does not move with every query.** It is rounded to CENTS («US$ 9,98») and a query
  costs between one and four tenths of a cent, so it takes between **three and eleven** queries for the
  figure to change. What does move every time is the panel, where each entry is exact to the micro
  («US$ -0,001764»).
- **The balance is read again** at startup, at the end of each query, after a 402 and when the panel is
  expanded. Never on a timer.
- **No route returns the sealed breakdown.** It contains the rates and the margin, which are internal. What
  explains a charge to the user is its tokens, and those come from the receipt.

## 7. When it runs out

The check is `saldo > 0` and it happens **before spending a token**: the query answers **402 Payment
Required** with the reason in writing, and the user sees the message box blocked with a note below saying
what happened and what to do («Escríbele al operador para recargar»). It is not shown in red, because
running out of balance is not a failure.

Three consequences:

- **The question that was not sent goes back to the text field**, so the user does not lose it.
- **The balance can go negative**, by at most one charge PER QUERY IN FLIGHT, because simultaneous requests
  from one account are not serialised (measured: between 0.001 and 0.004 US$). The tokens are only known at
  the end, and there is no reservation mechanism. An account in debt is blocked just like one at zero, and
  its balance is shown as «US$ -0,00», not «US$ 0,00».
- **Looking at the account costs nothing and is never blocked.** An account at zero is the one that most
  needs to open its ledger to understand why.

To unblock someone: `leyes deposito`. The positive balance lifts the block on their screen as soon as it
reads the account again.

## 8. What this system does NOT do

- **No payment gateway.** The operator credits the deposit by hand and the payment happens outside.
- **No invoicing and no receipts for SUNAT** (the Peruvian tax authority).
- **No refunds through the interface.** The operator writes a corrective deposit (§3).
- **No low-balance email alerts.**
- **No dynamic prices** from the provider's API: the operator sets them here.
- **No daily spending caps.** The balance IS the cap.
