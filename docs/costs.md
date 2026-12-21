# Cost estimates and monthly budgets

English | [한국어](costs.ko.md)

Apply migration 052. The **Admin console → Usage and limits → Cost estimates and budgets** section is available to site administrators. It starts with no model prices and no budget warnings.

## Set model prices

1. Copy the exact case-sensitive model ID from the usage report. A price applies to that ID across all connections. Distinct deployments that need different prices should expose different IDs.
2. Enter USD per million tokens for uncached input, cached input and output. Set the cached rate equal to the input rate for models without a discount.
3. Leave the allowance at zero to use only reported tokens. If a provider frequently omits input or output counts, an administrator can assign a fixed supplementary USD amount for missing components per incomplete call. It applies once even when both counts are missing.
4. Save and review the usage table or CSV. Editing or removing a price recalculates historical estimates on the next query. Save a CSV before a price change if you need the previous estimate.

## Read an estimate

The report charges cached tokens once, capped at the input total within each daily user, workspace and model group. It treats input without a reported cache count as uncached. The CSV separates `token_cost_usd` derived from reported counts, `allowance_usd` for incomplete calls and `unpriced_calls`. A row containing only unpriced calls has blank cost fields. Mixed rows sum the priced portion. Incomplete and unpriced calls can overlap.

For example, one million input tokens including 200,000 cached tokens and 500,000 output tokens at rates of 2, 0.25 and 6 USD yield 4.65 USD. Two incomplete calls with an allowance of 0.10 USD each raise this estimate to 4.85 USD. Provider rounding, fees and volume discounts may affect actual charges.

## Set a warning

Choose **Set a user budget**, select an account and enter a positive monthly amount. **Budget reached** appears when the estimate including allowances meets or exceeds the budget across that account's workspaces. This panel always uses the current UTC calendar month regardless of report filters. **Partial usage** flags incomplete or unpriced calls. A dash indicates that the estimate is unavailable.

Warnings are advisory. Use **Monthly limits** for run admission. Estimates never alter reported token counts or quota decisions.
