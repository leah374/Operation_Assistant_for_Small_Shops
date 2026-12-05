"""Integer-fen ledger aggregation and versioned accounting formulas."""
from collections import defaultdict
from fractions import Fraction

FORMULAS = {
    'net-sales-v1': ('net_fen', 'fen', ('paid_sales_effect', 'refund_effect')),
    'paid-sales-order-ticket-v1': ('paid_fen', 'fen', ('paid_orders_effect', 'ticket_paid_effect')),
    'ticket-items-price-v1': ('ticket_fen', 'fen_per_order', ('items_per_order_effect', 'unit_paid_effect')),
    'average-price-mix-v1': ('unit_fen', 'fen_per_item', ('item_mix_effect', 'same_item_price_effect')),
    'refund-count-amount-v1': ('refund_fen', 'fen', ('refund_orders_effect', 'refund_per_order_effect')),
    'online-orders-funnel-v1': ('paid_orders', 'orders', ('visits_effect', 'conversion_effect')),
    'net-sales-three-factor-v1': ('net_fen', 'fen', ('paid_orders_effect', 'ticket_paid_effect', 'refund_effect')),
}

METRIC_FIELDS = {'net_fen', 'paid_fen', 'refund_fen', 'units', 'paid_orders', 'refund_orders'}


def aggregate(rows):
    order_ids, refund_ids = set(), set()
    value = dict.fromkeys(METRIC_FIELDS, 0)
    for row in rows:
        value['net_fen'] += row['net']
        value['paid_fen'] += row['line_paid']
        value['refund_fen'] += row['refund']
        value['units'] += row['qty']
        order_ids.add(row['id'])
        if row['refund'] > 0:
            refund_ids.add(row['id'])
    value['paid_orders'] = len(order_ids)
    value['refund_orders'] = len(refund_ids)
    return value


def symmetric(n0, n1, total0, total1):
    """A zero denominator is assigned the observed other-side rate for attribution only."""
    r0 = Fraction(total0, n0) if n0 else None
    r1 = Fraction(total1, n1) if n1 else None
    a = r0 if r0 is not None else (r1 or Fraction(0))
    b = r1 if r1 is not None else a
    return (n1 - n0) * (a + b) / 2, (b - a) * Fraction(n0 + n1, 2)


def wire(number):
    return int(number) if number.denominator == 1 else float(number)


def decompose(formula, current, baseline, *, funnel=None):
    metric, unit, keys = FORMULAS[formula]
    a, b = aggregate(current), aggregate(baseline)
    flags = []
    if formula == 'net-sales-v1':
        before, after = b['net_fen'], a['net_fen']
        parts = a['paid_fen'] - b['paid_fen'], b['refund_fen'] - a['refund_fen']
    elif formula in ('paid-sales-order-ticket-v1', 'net-sales-three-factor-v1', 'refund-count-amount-v1'):
        count, amount = ('refund_orders', 'refund_fen') if formula.startswith('refund') else ('paid_orders', 'paid_fen')
        if not a[count] or not b[count]:
            flags.append('分母为零的一侧无可观测均值，分解借用另一侧均值；不推断其实际价格')
        before, after = b[amount], a[amount]
        parts = symmetric(b[count], a[count], before, after)
        if formula == 'net-sales-three-factor-v1':
            before, after = b['net_fen'], a['net_fen']
            parts += (b['refund_fen'] - a['refund_fen'],)
    elif formula == 'online-orders-funnel-v1':
        if not funnel or funnel['status'] != 'ok':
            return {'status':'unavailable','formula':formula,'reason':'缺少覆盖同一窗口、同渠道的两期访问与支付订单'}
        before, after = funnel['baseline_orders'], funnel['actual_orders']
        parts = symmetric(funnel['baseline_visits'], funnel['actual_visits'], before, after)
        flags.append('访问为模拟会话数；模拟访问由支付订单推算，无法独立验证客流或转化变化')
    else:
        denom = 'paid_orders' if formula.startswith('ticket') else 'units'
        if not a[denom] or not b[denom]:
            return {'status':'unavailable','formula':formula,'reason':'至少一侧没有可观测均值'}
        before, after = Fraction(b['paid_fen'], b[denom]), Fraction(a['paid_fen'], a[denom])
        if formula.startswith('ticket'):
            units0, units1 = Fraction(b['units'], b[denom]), Fraction(a['units'], a[denom])
            price0, price1 = Fraction(b['paid_fen'], b['units']), Fraction(a['paid_fen'], a['units'])
            parts = ((units1 - units0) * (price0 + price1) / 2, (price1 - price0) * (units0 + units1) / 2)
        else:
            def product_totals(rows):
                grouped = defaultdict(lambda: [0, 0])
                for row in rows:
                    counts = grouped[row['product_id']]
                    counts[0] += row['qty']
                    counts[1] += row['line_paid']
                return grouped
            current_products, baseline_products = product_totals(current), product_totals(baseline)
            mix, price = Fraction(0), Fraction(0)
            for sku in sorted(current_products.keys() | baseline_products.keys()):
                q1, p1 = current_products[sku]
                q0, p0 = baseline_products[sku]
                t1 = Fraction(p1, q1) if q1 else Fraction(p0, q0)
                t0 = Fraction(p0, q0) if q0 else t1
                s1, s0 = Fraction(q1, a['units']), Fraction(q0, b['units'])
                mix += (s1 - s0) * (t1 + t0) / 2
                price += (t1 - t0) * (s1 + s0) / 2
            parts = mix, price
            flags.append('进出样本的商品仅贡献组合变化；同商品实收差可含优惠、渠道或规格差异')
    delta = after - before
    error = Fraction(delta) - sum(parts)
    return {'status':'ok','formula':formula,'target_metric':metric,'unit':unit,
            'current':wire(Fraction(after)),'baseline':wire(Fraction(before)),'delta':wire(Fraction(delta)),
            'components':[{'factor':k,'effect':wire(Fraction(v))} for k,v in zip(keys,parts)],
            'reconciliation_error':wire(error),'additive':error == 0,'causal':False,'limitations':flags}
