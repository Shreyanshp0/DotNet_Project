using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace DotNet_Project.Services;

public sealed class EmotionalObservationRetentionService(
    IServiceScopeFactory scopeFactory,
    ILogger<EmotionalObservationRetentionService> logger) : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                await using var scope = scopeFactory.CreateAsyncScope();
                var memoryService = scope.ServiceProvider.GetRequiredService<IEmotionalMemoryService>();
                var deleted = await memoryService.DeleteExpiredObservationsAsync(cancellationToken: stoppingToken);
                if (deleted > 0)
                {
                    logger.LogInformation("Removed {Count} expired emotional observations.", deleted);
                }
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                break;
            }
            catch (Exception ex)
            {
                logger.LogError(ex, "Emotional observation retention cleanup failed.");
            }

            try
            {
                await Task.Delay(TimeSpan.FromHours(6), stoppingToken);
            }
            catch (OperationCanceledException)
            {
                break;
            }
        }
    }
}
