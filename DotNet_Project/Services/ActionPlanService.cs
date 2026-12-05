using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Services;

public interface IActionPlanService
{
    Task<List<ActionPlanSummaryDto>> GetParentPlansAsync(string parentUserId, int? childProfileId = null, string? status = null, CancellationToken cancellationToken = default);
    Task<ActionPlanDetailDto?> GetParentPlanDetailAsync(string parentUserId, int planId, CancellationToken cancellationToken = default);
    Task<ActionPlanDetailDto> CreatePlanAsync(string parentUserId, CreateActionPlanRequest request, CancellationToken cancellationToken = default);
    Task<ActionPlanDetailDto?> UpdatePlanAsync(string parentUserId, int planId, UpdateActionPlanRequest request, CancellationToken cancellationToken = default);
    Task<bool> UpdatePlanStatusAsync(string parentUserId, int planId, string status, CancellationToken cancellationToken = default);
    Task<ActionItemDetailDto?> AddItemToPlanAsync(string parentUserId, int planId, CreateActionItemRequest request, CancellationToken cancellationToken = default);
    Task<List<ActionPlanDetailDto>> GetChildActivePlansAsync(int childProfileId, CancellationToken cancellationToken = default);
    Task<ActionItemCompletionDto> RecordChildCompletionAsync(int childProfileId, int actionItemId, SubmitCompletionRequest request, CancellationToken cancellationToken = default);
    Task<ActionPlanFeedbackSummary> GetChildFeedbackSummaryAsync(int childProfileId, CancellationToken cancellationToken = default);
    ActionPlanProgressDto CalculateProgress(WellbeingActionPlan plan);
}

public class ActionPlanService(ApplicationDbContext db) : IActionPlanService
{
    public async Task<List<ActionPlanSummaryDto>> GetParentPlansAsync(
        string parentUserId,
        int? childProfileId = null,
        string? status = null,
        CancellationToken cancellationToken = default)
    {
        var query = db.WellbeingActionPlans
            .AsNoTracking()
            .Include(p => p.ChildProfile)
            .Include(p => p.Items)
                .ThenInclude(i => i.Completions)
            .Where(p => p.CreatedByParentUserId == parentUserId && p.ChildProfile.ParentUserId == parentUserId);

        if (childProfileId.HasValue)
        {
            query = query.Where(p => p.ChildProfileId == childProfileId.Value);
        }

        if (!string.IsNullOrWhiteSpace(status) && ActionPlanStatuses.All.Contains(status))
        {
            query = query.Where(p => p.Status == status);
        }

        var plans = await query
            .OrderByDescending(p => p.UpdatedAt)
            .ToListAsync(cancellationToken);

        return plans.Select(p => new ActionPlanSummaryDto
        {
            Id = p.Id,
            ChildProfileId = p.ChildProfileId,
            ChildName = p.ChildProfile.ChildName,
            Title = p.Title,
            Description = p.Description,
            Goal = p.Goal,
            Status = p.Status,
            StartDate = p.StartDate,
            EndDate = p.EndDate,
            Progress = CalculateProgress(p)
        }).ToList();
    }

    public async Task<ActionPlanDetailDto?> GetParentPlanDetailAsync(
        string parentUserId,
        int planId,
        CancellationToken cancellationToken = default)
    {
        var plan = await db.WellbeingActionPlans
            .AsNoTracking()
            .Include(p => p.ChildProfile)
            .Include(p => p.Items.OrderBy(i => i.DisplayOrder))
                .ThenInclude(i => i.Completions.OrderByDescending(c => c.UpdatedAt))
            .FirstOrDefaultAsync(p => p.Id == planId &&
                                      p.CreatedByParentUserId == parentUserId &&
                                      p.ChildProfile.ParentUserId == parentUserId, cancellationToken);

        return plan is null ? null : MapPlanDetail(plan);
    }

    public async Task<ActionPlanDetailDto> CreatePlanAsync(
        string parentUserId,
        CreateActionPlanRequest request,
        CancellationToken cancellationToken = default)
    {
        var ownsChild = await db.ChildProfiles
            .AsNoTracking()
            .AnyAsync(c => c.Id == request.ChildProfileId && c.ParentUserId == parentUserId, cancellationToken);

        if (!ownsChild)
        {
            throw new UnauthorizedAccessException("Child profile not found or not owned by parent.");
        }

        if (request.EndDate.HasValue && request.EndDate.Value < request.StartDate)
        {
            throw new ArgumentException("End date cannot be earlier than start date.");
        }

        var status = ActionPlanStatuses.All.Contains(request.Status)
            ? request.Status
            : ActionPlanStatuses.Active;

        var now = DateTime.UtcNow;
        var plan = new WellbeingActionPlan
        {
            ChildProfileId = request.ChildProfileId,
            CreatedByParentUserId = parentUserId,
            Title = request.Title.Trim(),
            Description = request.Description?.Trim() ?? string.Empty,
            Goal = request.Goal?.Trim() ?? string.Empty,
            Status = status,
            StartDate = request.StartDate,
            EndDate = request.EndDate,
            CreatedAt = now,
            UpdatedAt = now
        };

        var order = 1;
        foreach (var itemReq in request.Items ?? new List<CreateActionItemRequest>())
        {
            if (string.IsNullOrWhiteSpace(itemReq.Title)) continue;
            plan.Items.Add(BuildActionItem(itemReq, order++, now));
        }

        db.WellbeingActionPlans.Add(plan);
        await db.SaveChangesAsync(cancellationToken);

        return (await GetParentPlanDetailAsync(parentUserId, plan.Id, cancellationToken))!;
    }

    public async Task<ActionPlanDetailDto?> UpdatePlanAsync(
        string parentUserId,
        int planId,
        UpdateActionPlanRequest request,
        CancellationToken cancellationToken = default)
    {
        var plan = await db.WellbeingActionPlans
            .Include(p => p.ChildProfile)
            .FirstOrDefaultAsync(p => p.Id == planId &&
                                      p.CreatedByParentUserId == parentUserId &&
                                      p.ChildProfile.ParentUserId == parentUserId, cancellationToken);

        if (plan is null) return null;

        if (request.EndDate.HasValue && request.EndDate.Value < request.StartDate)
        {
            throw new ArgumentException("End date cannot be earlier than start date.");
        }

        if (!ActionPlanStatuses.All.Contains(request.Status))
        {
            throw new ArgumentException("Invalid action plan status.");
        }

        plan.Title = request.Title.Trim();
        plan.Description = request.Description?.Trim() ?? string.Empty;
        plan.Goal = request.Goal?.Trim() ?? string.Empty;
        plan.Status = request.Status;
        plan.StartDate = request.StartDate;
        plan.EndDate = request.EndDate;
        plan.UpdatedAt = DateTime.UtcNow;

        await db.SaveChangesAsync(cancellationToken);
        return await GetParentPlanDetailAsync(parentUserId, plan.Id, cancellationToken);
    }

    public async Task<bool> UpdatePlanStatusAsync(
        string parentUserId,
        int planId,
        string status,
        CancellationToken cancellationToken = default)
    {
        if (!ActionPlanStatuses.All.Contains(status)) return false;

        var plan = await db.WellbeingActionPlans
            .Include(p => p.ChildProfile)
            .FirstOrDefaultAsync(p => p.Id == planId &&
                                      p.CreatedByParentUserId == parentUserId &&
                                      p.ChildProfile.ParentUserId == parentUserId, cancellationToken);

        if (plan is null) return false;

        plan.Status = status;
        plan.UpdatedAt = DateTime.UtcNow;
        await db.SaveChangesAsync(cancellationToken);
        return true;
    }

    public async Task<ActionItemDetailDto?> AddItemToPlanAsync(
        string parentUserId,
        int planId,
        CreateActionItemRequest request,
        CancellationToken cancellationToken = default)
    {
        var plan = await db.WellbeingActionPlans
            .Include(p => p.ChildProfile)
            .Include(p => p.Items)
            .FirstOrDefaultAsync(p => p.Id == planId &&
                                      p.CreatedByParentUserId == parentUserId &&
                                      p.ChildProfile.ParentUserId == parentUserId, cancellationToken);

        if (plan is null) return null;

        var nextOrder = plan.Items.Count > 0 ? plan.Items.Max(i => i.DisplayOrder) + 1 : 1;
        var item = BuildActionItem(request, nextOrder, DateTime.UtcNow);
        plan.Items.Add(item);
        plan.UpdatedAt = DateTime.UtcNow;

        await db.SaveChangesAsync(cancellationToken);
        return MapItemDetail(item);
    }

    public async Task<List<ActionPlanDetailDto>> GetChildActivePlansAsync(
        int childProfileId,
        CancellationToken cancellationToken = default)
    {
        var plans = await db.WellbeingActionPlans
            .AsNoTracking()
            .Include(p => p.ChildProfile)
            .Include(p => p.Items.OrderBy(i => i.DisplayOrder))
                .ThenInclude(i => i.Completions.Where(c => c.ChildProfileId == childProfileId).OrderByDescending(c => c.UpdatedAt))
            .Where(p => p.ChildProfileId == childProfileId && p.Status == ActionPlanStatuses.Active)
            .OrderByDescending(p => p.StartDate)
            .ToListAsync(cancellationToken);

        return plans.Select(MapPlanDetail).ToList();
    }

    public async Task<ActionItemCompletionDto> RecordChildCompletionAsync(
        int childProfileId,
        int actionItemId,
        SubmitCompletionRequest request,
        CancellationToken cancellationToken = default)
    {
        if (!ActionItemCompletionStatuses.ChildSubmittable.Contains(request.Status))
        {
            throw new ArgumentException("Invalid completion status.");
        }

        if (request.HelpfulnessRating.HasValue && (request.HelpfulnessRating.Value < 1 || request.HelpfulnessRating.Value > 5))
        {
            throw new ArgumentException("Helpfulness rating must be between 1 and 5.");
        }

        if (request.Feedback?.Length > 1000)
        {
            throw new ArgumentException("Feedback cannot exceed 1000 characters.");
        }

        var item = await db.WellbeingActionItems
            .Include(i => i.ActionPlan)
            .FirstOrDefaultAsync(i => i.Id == actionItemId &&
                                      i.ActionPlan.ChildProfileId == childProfileId &&
                                      i.ActionPlan.Status == ActionPlanStatuses.Active, cancellationToken);

        if (item is null)
        {
            throw new UnauthorizedAccessException("Action item not found or not accessible for this child.");
        }

        var occurrenceDate = item.RecurrenceType == RecurrenceTypes.None
            ? DateOnly.MinValue
            : request.OccurrenceDate ?? GetTodayIst();

        var existing = await db.ActionItemCompletions
            .FirstOrDefaultAsync(c => c.ActionItemId == actionItemId &&
                                      c.ChildProfileId == childProfileId &&
                                      c.OccurrenceDate == occurrenceDate, cancellationToken);

        var now = DateTime.UtcNow;

        if (existing is not null)
        {
            if (existing.Status == ActionItemCompletionStatuses.Completed)
            {
                throw new InvalidOperationException("This activity occurrence has already been completed.");
            }

            existing.Status = request.Status;
            existing.CompletedAt = request.Status == ActionItemCompletionStatuses.Completed ? now : null;
            existing.Feedback = string.IsNullOrWhiteSpace(request.Feedback) ? existing.Feedback : request.Feedback.Trim();
            existing.HelpfulnessRating = request.HelpfulnessRating ?? existing.HelpfulnessRating;
            existing.UpdatedAt = now;
        }
        else
        {
            existing = new ActionItemCompletion
            {
                ActionItemId = actionItemId,
                ChildProfileId = childProfileId,
                OccurrenceDate = occurrenceDate,
                Status = request.Status,
                CompletedAt = request.Status == ActionItemCompletionStatuses.Completed ? now : null,
                Feedback = string.IsNullOrWhiteSpace(request.Feedback) ? null : request.Feedback.Trim(),
                HelpfulnessRating = request.HelpfulnessRating,
                CreatedAt = now,
                UpdatedAt = now
            };
            db.ActionItemCompletions.Add(existing);
        }

        await db.SaveChangesAsync(cancellationToken);

        return new ActionItemCompletionDto
        {
            Id = existing.Id,
            ActionItemId = existing.ActionItemId,
            OccurrenceDate = existing.OccurrenceDate,
            Status = existing.Status,
            CompletedAt = existing.CompletedAt,
            Feedback = existing.Feedback,
            HelpfulnessRating = existing.HelpfulnessRating,
            UpdatedAt = existing.UpdatedAt
        };
    }

    public async Task<ActionPlanFeedbackSummary> GetChildFeedbackSummaryAsync(
        int childProfileId,
        CancellationToken cancellationToken = default)
    {
        var items = await db.WellbeingActionItems
            .AsNoTracking()
            .Include(i => i.ActionPlan)
            .Include(i => i.Completions.Where(c => c.ChildProfileId == childProfileId))
            .Where(i => i.ActionPlan.ChildProfileId == childProfileId)
            .ToListAsync(cancellationToken);

        var categoryRatings = new Dictionary<string, List<int>>(StringComparer.OrdinalIgnoreCase);
        var categorySkipped = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        var recentTitles = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var recentCompletedTitles = new List<(DateTime UpdatedAt, string Title)>();
        var recentSkippedTitles = new List<(DateTime UpdatedAt, string Title)>();
        var recentCutoff = DateTime.UtcNow.AddDays(-30);
        var totalCompleted = 0;
        var totalSkipped = 0;
        var totalPostponed = 0;

        foreach (var item in items)
        {
            recentTitles.Add(item.Title);
            foreach (var c in item.Completions)
            {
                if (c.Status == ActionItemCompletionStatuses.Completed)
                {
                    totalCompleted++;
                    if (c.UpdatedAt >= recentCutoff) recentCompletedTitles.Add((c.UpdatedAt, item.Title));
                }
                else if (c.Status == ActionItemCompletionStatuses.Skipped)
                {
                    totalSkipped++;
                    categorySkipped[item.Category] = categorySkipped.GetValueOrDefault(item.Category) + 1;
                    if (c.UpdatedAt >= recentCutoff) recentSkippedTitles.Add((c.UpdatedAt, item.Title));
                }
                else if (c.Status == ActionItemCompletionStatuses.Postponed) totalPostponed++;

                if (c.HelpfulnessRating is >= 1 and <= 5)
                {
                    if (!categoryRatings.TryGetValue(item.Category, out var list))
                    {
                        list = new List<int>();
                        categoryRatings[item.Category] = list;
                    }
                    list.Add(c.HelpfulnessRating.Value);
                }
            }
        }

        var avgRatings = categoryRatings.ToDictionary(
            kv => kv.Key,
            kv => Math.Round(kv.Value.Average(), 2),
            StringComparer.OrdinalIgnoreCase);

        var helpful = avgRatings.Where(kv => kv.Value >= 4.0).Select(kv => kv.Key).ToList();
        var unhelpfulOrSkipped = avgRatings.Where(kv => kv.Value <= 2.5).Select(kv => kv.Key)
            .Union(categorySkipped.Where(kv => kv.Value >= 2).Select(kv => kv.Key), StringComparer.OrdinalIgnoreCase)
            .ToList();

        return new ActionPlanFeedbackSummary
        {
            CategoryAverageRatings = avgRatings,
            HelpfulCategories = helpful,
            UnhelpfulOrSkippedCategories = unhelpfulOrSkipped,
            RecentAssignedTitles = recentTitles.Take(15).ToList(),
            RecentCompletedTitles = recentCompletedTitles
                .OrderByDescending(x => x.UpdatedAt)
                .Select(x => x.Title)
                .Distinct(StringComparer.OrdinalIgnoreCase)
                .Take(8)
                .ToList(),
            RecentSkippedTitles = recentSkippedTitles
                .OrderByDescending(x => x.UpdatedAt)
                .Select(x => x.Title)
                .Distinct(StringComparer.OrdinalIgnoreCase)
                .Take(8)
                .ToList(),
            TotalCompleted = totalCompleted,
            TotalSkipped = totalSkipped,
            TotalPostponed = totalPostponed
        };
    }

    public ActionPlanProgressDto CalculateProgress(WellbeingActionPlan plan)
    {
        var items = plan.Items ?? new List<WellbeingActionItem>();
        var total = items.Count;
        var completed = 0;
        var skipped = 0;
        var postponed = 0;
        var pending = 0;
        var feedbackCount = 0;
        var ratingDist = new Dictionary<int, int>();
        var topCategories = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);

        foreach (var item in items)
        {
            var latest = item.Completions?
                .OrderByDescending(c => c.UpdatedAt)
                .FirstOrDefault();

            var status = latest?.Status ?? ActionItemCompletionStatuses.Pending;
            switch (status)
            {
                case ActionItemCompletionStatuses.Completed:
                    completed++;
                    topCategories[item.Category] = topCategories.GetValueOrDefault(item.Category) + 1;
                    break;
                case ActionItemCompletionStatuses.Skipped:
                    skipped++;
                    break;
                case ActionItemCompletionStatuses.Postponed:
                    postponed++;
                    break;
                default:
                    pending++;
                    break;
            }

            if (item.Completions is not null)
            {
                foreach (var c in item.Completions)
                {
                    if (!string.IsNullOrWhiteSpace(c.Feedback)) feedbackCount++;
                    if (c.HelpfulnessRating is >= 1 and <= 5)
                    {
                        ratingDist[c.HelpfulnessRating.Value] = ratingDist.GetValueOrDefault(c.HelpfulnessRating.Value) + 1;
                    }
                }
            }
        }

        var effectiveTotal = total - postponed;
        var pct = effectiveTotal <= 0 ? 0.0 : Math.Round((double)completed / effectiveTotal * 100.0, 1);

        return new ActionPlanProgressDto
        {
            TotalAssigned = total,
            CompletedCount = completed,
            PendingCount = pending,
            SkippedCount = skipped,
            PostponedCount = postponed,
            CompletionPercentage = pct,
            FeedbackCount = feedbackCount,
            RatingDistribution = ratingDist,
            TopCompletedCategories = topCategories
        };
    }

    private static WellbeingActionItem BuildActionItem(CreateActionItemRequest req, int displayOrder, DateTime now)
    {
        var category = ActionItemCategories.All.Contains(req.Category)
            ? req.Category
            : ActionItemCategories.HealthyRoutine;
        var recurrence = RecurrenceTypes.All.Contains(req.RecurrenceType)
            ? req.RecurrenceType
            : RecurrenceTypes.None;

        return new WellbeingActionItem
        {
            Title = req.Title.Trim(),
            Description = req.Description?.Trim() ?? string.Empty,
            Instructions = req.Instructions?.Trim() ?? string.Empty,
            Category = category,
            EstimatedDurationMinutes = Math.Clamp(req.EstimatedDurationMinutes, 1, 180),
            DueDate = req.DueDate,
            RecurrenceType = recurrence,
            IsRequired = req.IsRequired,
            DisplayOrder = displayOrder,
            CreatedAt = now
        };
    }

    private ActionPlanDetailDto MapPlanDetail(WellbeingActionPlan p) => new()
    {
        Id = p.Id,
        ChildProfileId = p.ChildProfileId,
        ChildName = p.ChildProfile.ChildName,
        Title = p.Title,
        Description = p.Description,
        Goal = p.Goal,
        Status = p.Status,
        StartDate = p.StartDate,
        EndDate = p.EndDate,
        Progress = CalculateProgress(p),
        Items = p.Items.OrderBy(i => i.DisplayOrder).Select(MapItemDetail).ToList()
    };

    private static ActionItemDetailDto MapItemDetail(WellbeingActionItem i)
    {
        var completions = (i.Completions ?? new List<ActionItemCompletion>())
            .OrderByDescending(c => c.UpdatedAt)
            .Select(c => new ActionItemCompletionDto
            {
                Id = c.Id,
                ActionItemId = c.ActionItemId,
                OccurrenceDate = c.OccurrenceDate,
                Status = c.Status,
                CompletedAt = c.CompletedAt,
                Feedback = c.Feedback,
                HelpfulnessRating = c.HelpfulnessRating,
                UpdatedAt = c.UpdatedAt
            })
            .ToList();

        var latest = completions.FirstOrDefault();
        return new ActionItemDetailDto
        {
            Id = i.Id,
            Title = i.Title,
            Description = i.Description,
            Instructions = i.Instructions,
            Category = i.Category,
            EstimatedDurationMinutes = i.EstimatedDurationMinutes,
            DueDate = i.DueDate,
            RecurrenceType = i.RecurrenceType,
            IsRequired = i.IsRequired,
            DisplayOrder = i.DisplayOrder,
            CurrentStatus = latest?.Status ?? ActionItemCompletionStatuses.Pending,
            LatestCompletion = latest,
            Completions = completions
        };
    }

    private static DateOnly GetTodayIst()
    {
        var istZone = WeeklyInsightService.GetKolkataTimeZone();
        return DateOnly.FromDateTime(TimeZoneInfo.ConvertTimeFromUtc(DateTime.UtcNow, istZone));
    }
}
