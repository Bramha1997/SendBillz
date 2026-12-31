using CommunityToolkit.Mvvm.ComponentModel;
using System.Windows.Input;

namespace SendBillz.Models
{
    public class InvoiceItem : ObservableObject
    {
        private string description = string.Empty;
        private int quantity = 1;
        private decimal unitPrice;
        private decimal discount;
        private decimal gstRate = 0m;

        public string Description { get => description; set => SetProperty(ref description, value); }
        public int Quantity { get => quantity; set => SetProperty(ref quantity, value); }
        public decimal UnitPrice { get => unitPrice; set => SetProperty(ref unitPrice, value); }
        public decimal Discount { get => discount; set => SetProperty(ref discount, value); }
        public decimal GstRate { get => gstRate; set => SetProperty(ref gstRate, value); }

        public ICommand RemoveCommand { get; set; }
    }
}
