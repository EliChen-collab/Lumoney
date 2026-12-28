import sys, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import tax_service

class SalesTaxTests(unittest.TestCase):
    def test_exclusive_tax_components(self):
        result=tax_service.calculate_sales_tax("100",[{"name":"GST","rate":5},{"name":"PST","rate":7}],"exclusive")
        self.assertEqual(result["subtotal"],100)
        self.assertEqual(result["tax"],12)
        self.assertEqual(result["total"],112)
        self.assertEqual(sum(x["amount"] for x in result["components"]),12)
    def test_inclusive_tax_extraction(self):
        result=tax_service.calculate_sales_tax("112",[{"name":"GST","rate":5},{"name":"PST","rate":7}],"inclusive")
        self.assertEqual(result["subtotal"],100)
        self.assertEqual(result["tax"],12)
        self.assertEqual(result["total"],112)
    def test_tax_rate_validation(self):
        for components in ([{"name":"GST","rate":101}],[{"name":"","rate":5}],[{"name":"A","rate":60},{"name":"B","rate":50}],"invalid"):
            with self.subTest(components=components), self.assertRaises(ValueError):
                tax_service.calculate_sales_tax(100,components)
    def test_income_tax_estimate_uses_user_supplied_effective_rate(self):
        result=tax_service.estimate_income_tax(80000,10000,25)
        self.assertEqual(result["estimated_taxable_income"],70000)
        self.assertEqual(result["estimated_annual_tax"],17500)
        self.assertEqual(result["estimated_monthly_tax"],1458.33)
    def test_rejects_negative_income_and_out_of_range_rate(self):
        with self.assertRaises(ValueError): tax_service.estimate_income_tax(-1)
        with self.assertRaises(ValueError): tax_service.estimate_income_tax(50000,0,61)

if __name__=="__main__": unittest.main()
