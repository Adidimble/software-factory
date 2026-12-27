```json
{
  "name": "expense-tracker",
  "summary": "Record what you spend, see where it went, optionally detect it from bank SMS.",
  "triggers": ["expense", "spending", "budget", "debited", "money tracker"],
  "stack_default": "android",
  "interface_default": "mobile app"
}
```

## What an expense tracker means when nobody says

Open it, type an amount, save. That path has to take a few seconds or people stop
using it. An expense has an amount, a merchant or note, a category, and a date
that defaults to now. The main screen shows this month's total and the expenses,
newest first. Expenses can be edited and deleted. Data survives a restart.

## Detecting expenses from bank SMS, when asked for

Banks send a message for each transaction. Typical debits (formats vary by bank):

- `Rs.250.00 debited from A/c XX1234 on 12-01-26 to VPA swiggy@icici. UPI Ref 601234567890`
- `INR 1,499.00 spent on HDFC Bank Card x4321 at AMAZON on 2026-01-12`
- `Your A/c X9876 is debited for Rs 500 on 12Jan26 and credited to a/c X1111 (UPI Ref no 6012...)`
- `Sent Rs.80.00 From HDFC Bank A/C x1234 To RAMESH TEA STALL On 12/01/26`
- `Rs 2000 withdrawn at ATM from A/c XX1234. Avl Bal Rs 10,500.00`

Messages that look similar and are **not** expenses:

- money in: `credited`, `received`, `refund` (but see the third example above:
  "debited ... and credited to" is still a debit from the user's account)
- OTPs: `123456 is your OTP for txn of Rs 999` - nothing has been spent yet
- failed, declined or reversed transactions
- future or possible ones: `will be debited`, `due`, `payment request`, `autopay
  scheduled`, mandates
- balance statements and marketing: `Get a loan of Rs 5,00,000`
- a phishing text from an ordinary phone number that imitates a bank. Bank sender
  ids are alphanumeric (`VM-HDFCBK`), never a ten-digit number.

The amount to record is the transaction amount, not the available balance that
appears later in the same message. Indian digit grouping is `1,23,456.78`.

Two paths, and both are expected: new messages as they arrive, and a one-off scan
of the existing inbox. Running the scan twice must not record anything twice.

## Standard acceptance criteria

- WHEN an expense with a positive amount is saved, THEN it shall appear in the
  list and in the month's total.
- WHEN the amount is empty, zero, negative or not a number, THEN nothing shall be
  saved and the user shall see why.
- WHEN the app is restarted, THEN previously saved expenses shall still be there.
- WHEN an expense is deleted, THEN the total shall fall by its amount.
- WHEN a debit SMS arrives, THEN the amount and merchant shall be extracted.
- WHEN a non-expense message arrives, THEN no expense shall be created.
- WHEN the same SMS is processed twice, THEN one expense shall exist.

## Things to flag as assumptions when unstated

- **Everything stays on the phone.** No account, no server, no INTERNET
  permission. Reading bank SMS makes this load-bearing.
- Currency: rupees when the request mentions "debited" style SMS.
- Detected expenses are added straight away, visibly marked as from SMS, and can
  be edited or deleted. The alternative is an approval queue.
- Installed directly as an APK. Google Play restricts SMS permissions to a few
  app categories, so publishing there would need a different approach.
- No budgets, recurring expenses, charts, export or multi-currency.

## Risks a reviewer should look for

- Recording an OTP, a refund, or the available balance as an expense.
- Floating-point money.
- Raw SMS bodies written to logs, or stored when only a hash is needed.
- Two genuine purchases of the same amount on one day merged as duplicates.
- The app being unusable when the SMS permission is refused.
