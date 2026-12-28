"""Transparent, configurable tax calculations for Lumoney.

Sales-tax profiles are user-editable estimates. Income-tax planning intentionally
uses a user-supplied effective rate; it is not a statutory tax-return engine.
"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("999999999999")

def _money(value, label="Amount"):
    if isinstance(value, bool):
        raise ValueError(label + " must be a positive number.")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(label + " must be a positive number.") from None
    if not result.is_finite() or result < 0 or result > MAX_AMOUNT:
        raise ValueError(label + " is outside the supported range.")
    return result

def normalize_components(components):
    if not isinstance(components, list) or len(components) > 8:
        raise ValueError("Provide up to 8 tax components.")
    clean=[]
    for item in components:
        if not isinstance(item, dict):
            raise ValueError("Each tax component must be an object.")
        name=item.get("name")
        if not isinstance(name,str) or not name.strip() or len(name.strip())>40:
            raise ValueError("Each tax component needs a short name.")
        rate=_money(item.get("rate"), "Tax rate")
        if rate > 100:
            raise ValueError("Tax rates must be between 0 and 100 percent.")
        clean.append({"name":name.strip(),"rate":rate})
    if sum((x["rate"] for x in clean), Decimal("0")) > 100:
        raise ValueError("Combined tax rate cannot exceed 100 percent.")
    return clean

def calculate_sales_tax(amount, components, mode="exclusive"):
    value=_money(amount)
    clean=normalize_components(components)
    if mode not in {"inclusive","exclusive"}:
        raise ValueError("Tax mode must be inclusive or exclusive.")
    rate=sum((x["rate"] for x in clean), Decimal("0"))/Decimal("100")
    if mode=="inclusive":
        subtotal=(value/(Decimal("1")+rate)).quantize(CENT, rounding=ROUND_HALF_UP)
        total=value.quantize(CENT, rounding=ROUND_HALF_UP)
        tax=(total-subtotal).quantize(CENT)
    else:
        subtotal=value.quantize(CENT, rounding=ROUND_HALF_UP)
        tax=(subtotal*rate).quantize(CENT, rounding=ROUND_HALF_UP)
        total=subtotal+tax
    component_rows=[]
    allocated=Decimal("0")
    for index,item in enumerate(clean):
        part=(subtotal*item["rate"]/Decimal("100")).quantize(CENT,rounding=ROUND_HALF_UP)
        if index==len(clean)-1 and mode=="inclusive":
            part=tax-allocated
        allocated+=part
        component_rows.append({"name":item["name"],"rate":float(item["rate"]),"amount":float(part)})
    if clean and mode=="exclusive" and allocated!=tax:
        component_rows[-1]["amount"]=float(Decimal(str(component_rows[-1]["amount"]))+(tax-allocated))
    return {"subtotal":float(subtotal),"tax":float(tax),"total":float(total),
            "effective_rate":float(rate*100),"mode":mode,"components":component_rows}

def estimate_income_tax(annual_income, deductions=0, effective_rate=20):
    income=_money(annual_income,"Annual income")
    deduction=_money(deductions,"Deductions")
    rate=_money(effective_rate,"Effective tax rate")
    if rate>60:
        raise ValueError("Estimated effective tax rate must be between 0 and 60 percent.")
    taxable=max(Decimal("0"),income-deduction)
    annual=(taxable*rate/Decimal("100")).quantize(CENT,rounding=ROUND_HALF_UP)
    return {"annual_income":float(income),"deductions":float(deduction),
            "estimated_taxable_income":float(taxable),"effective_rate":float(rate),
            "estimated_annual_tax":float(annual),"estimated_monthly_tax":float((annual/12).quantize(CENT,rounding=ROUND_HALF_UP)),
            "estimated_after_tax_income":float(income-annual)}
