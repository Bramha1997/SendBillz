namespace SendBillz.Interfaces
{
    public interface IDialogService
    {
        /// <summary>
        /// Method to show alert box
        /// </summary>
        /// <param name="title"></param>
        /// <param name="message"></param>
        /// <param name="cancel"></param>
        /// <param name="cancellationToken"></param>
        /// <returns></returns>
        Task ShowAlertAsync(string title, string message, string cancel, CancellationToken cancellationToken = default);
    }
}
