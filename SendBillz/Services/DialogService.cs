using SendBillz.Interfaces;

namespace SendBillz.Services
{
    public class DialogService : IDialogService
    {
        public async Task ShowAlertAsync(string title, string message, string cancel, CancellationToken cancellationToken = default)
        {
            var page = Application.Current?.Windows.FirstOrDefault()?.Page;
            if (page is not null)
            {
                await page.DisplayAlertAsync(title, message, cancel);
            }
        }
    }
}
