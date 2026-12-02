using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services.Capabilities.Execution;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Services.Capabilities.Handlers;

public sealed class NavigationOpenPageHandler : ICapabilityHandler
{
    public string CapabilityId => "navigation.open_page";

    private static readonly Dictionary<string, (string Route, string[] Roles, bool NeedsChildQuery)> ApprovedRoutes =
        new(StringComparer.OrdinalIgnoreCase)
        {
            ["child_dashboard"] = ("/Child/Index", ["Child"], false),
            ["journal"] = ("/Child/Journal", ["Child"], false),
            ["mood"] = ("/Child/Mood", ["Child"], false),
            ["child_mood_checkin"] = ("/Child/MoodCheckIn", ["Child"], false),
            ["child_insights"] = ("/Child/Insights", ["Child"], false),
            ["child_daily_insights"] = ("/Child/DailyInsights", ["Child"], false),
            ["relaxation"] = ("/Child/Relaxation", ["Child"], false),
            ["assessment"] = ("/Assessment/Index", ["Child"], false),
            ["child_buddy"] = ("/Child/Buddy", ["Child"], false),
            ["child_voice_buddy"] = ("/Child/VoiceBuddy", ["Child"], false),
            ["parent_dashboard"] = ("/Parent/Index", ["Parent"], false),
            ["parent_weekly_insights"] = ("/Parent/WeeklyInsights", ["Parent"], true),
            ["parent_daily_summary"] = ("/Parent/DailyWellbeingSummary", ["Parent"], true),
            ["parent_report"] = ("/Parent/Report", ["Parent"], true),
            ["parent_assessment_history"] = ("/Parent/History", ["Parent"], true),
            ["parent_child_details"] = ("/Parent/ChildDetails", ["Parent"], true),
            ["parent_buddy"] = ("/Parent/Buddy", ["Parent"], false),
            ["parent_voice_buddy"] = ("/Parent/VoiceBuddy", ["Parent"], false),
            ["demo"] = ("/Home/Demo", ["Child", "Parent"], false)
        };

    public Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var page = CapabilityHandlerHelpers.GetString(request.Parameters, "routeKey") ?? string.Empty;
        if (!ApprovedRoutes.TryGetValue(page, out var routeInfo))
        {
            return Task.FromResult(new CapabilityExecutionResult
            {
                CapabilityId = CapabilityId,
                CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
                Status = CapabilityExecutionStatus.ValidationFailed,
                SpokenSummary = "That page is not an approved MindCare destination.",
                Error = new CapabilityExecutionError { Code = "INVALID_ROUTE", Message = "Unapproved navigation target." }
            });
        }

        if (!routeInfo.Roles.Contains(context.Role, StringComparer.OrdinalIgnoreCase))
        {
            return Task.FromResult(new CapabilityExecutionResult
            {
                CapabilityId = CapabilityId,
                CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
                Status = CapabilityExecutionStatus.Rejected,
                SpokenSummary = "You don't have access to that page.",
                Error = new CapabilityExecutionError { Code = "ROLE_DENIED", Message = "Role cannot navigate to target page." }
            });
        }

        var finalRoute = routeInfo.Route;
        if (routeInfo.NeedsChildQuery)
        {
            var childId = context.ChildProfileId ?? CapabilityHandlerHelpers.GetInt(request.Parameters, "childProfileId");
            if (childId.HasValue && childId.Value > 0)
            {
                finalRoute = $"{routeInfo.Route}?childId={childId.Value}";
            }
            else if (string.Equals(page, "parent_weekly_insights", StringComparison.OrdinalIgnoreCase) ||
                     string.Equals(page, "parent_daily_summary", StringComparison.OrdinalIgnoreCase))
            {
                return Task.FromResult(new CapabilityExecutionResult
                {
                    CapabilityId = CapabilityId,
                    CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
                    Status = CapabilityExecutionStatus.ValidationFailed,
                    SpokenSummary = "Which child's page would you like me to open?",
                    Error = new CapabilityExecutionError { Code = "CHILD_REQUIRED", Message = "ChildProfileId is required for this parent page." }
                });
            }
        }

        return Task.FromResult(new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = $"Opening {page.Replace('_', ' ')} for you.",
            Data = new Dictionary<string, object?>
            {
                ["route"] = finalRoute,
                ["page"] = page,
                ["childProfileId"] = context.ChildProfileId
            }
        });
    }
}

public sealed class FixedNavigationHandler(string capabilityId, string route, string label) : ICapabilityHandler
{
    public string CapabilityId => capabilityId;

    public Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default) =>
        Task.FromResult(new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = $"Opening {label}.",
            Data = new Dictionary<string, object?> { ["route"] = route }
        });
}

public sealed class ActivityRecommendHandler(
    IActionPlanSuggestionService suggestionService) : ICapabilityHandler
{
    public string CapabilityId => "activity.recommend";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        if (!context.ChildProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        var suggestions = await suggestionService.GetPendingSuggestionsAsync(
            context.UserId, context.ChildProfileId.Value, cancellationToken);

        if (suggestions.Count == 0)
        {
            suggestions = await suggestionService.GenerateSuggestionsAsync(
                context.UserId, context.ChildProfileId.Value, cancellationToken);
        }

        var items = suggestions.Take(3).Select(s => new
        {
            title = s.SuggestedTitle,
            description = s.SuggestedDescription,
            category = s.Category,
            status = s.Status
        }).ToList();

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = items.Count > 0
                ? $"I found {items.Count} supportive activity suggestion(s) for your child."
                : "There are no new activity suggestions right now.",
            Data = new Dictionary<string, object?> { ["count"] = items.Count, ["suggestions"] = items }
        };
    }
}

public sealed class JournalGetEntriesHandler(
    IJournalService journalService,
    ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "journal.get_entries";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var childProfileId = await CapabilityHandlerHelpers.ResolveChildProfileIdAsync(db, context, cancellationToken);
        if (!childProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        var limit = CapabilityHandlerHelpers.GetInt(request.Parameters, "limit") ?? 5;
        var history = await journalService.GetHistoryAsync(childProfileId.Value, 1, Math.Clamp(limit, 1, 20));
        var entries = history.Entries.Select(i => new
        {
            id = i.Id,
            entryDate = i.EntryDate,
            emotion = i.Emotion,
            createdAt = i.CreatedAt
        }).ToList();

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = $"You have {history.TotalCount} journal entry(ies) recorded.",
            Data = new Dictionary<string, object?>
            {
                ["totalCount"] = history.TotalCount,
                ["entries"] = entries
            }
        };
    }
}

public sealed class MoodGetTodayHandler(
    IMoodService moodService,
    ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "mood.get_today";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var childProfileId = await CapabilityHandlerHelpers.ResolveChildProfileIdAsync(db, context, cancellationToken);
        if (!childProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        var today = await moodService.GetTodayEntriesAsync(childProfileId.Value);
        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = today.Entries.Count > 0
                ? $"You have {today.Entries.Count} mood check-in(s) today."
                : "You haven't logged a mood check-in yet today.",
            Data = new Dictionary<string, object?>
            {
                ["count"] = today.Entries.Count,
                ["entries"] = today.Entries.Select(e => new { id = e.Id, mood = e.Mood, createdAt = e.CreatedAt }).ToList()
            }
        };
    }
}

public sealed class AssessmentStartHandler : ICapabilityHandler
{
    public string CapabilityId => "assessment.start";

    public Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var questions = AssessmentQuestions.Definitions
            .OrderBy(kv => kv.Key)
            .Select(kv => new { questionId = kv.Key, text = kv.Value.Text, category = kv.Value.Category })
            .ToList();

        return Task.FromResult(new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = "Opening your wellbeing check-in questionnaire. This is for reflection only, not a medical diagnosis.",
            Data = new Dictionary<string, object?>
            {
                ["route"] = "/Assessment/Index",
                ["questionCount"] = questions.Count,
                ["questions"] = questions,
                ["validAnswers"] = AssessmentQuestions.ValidAnswers.ToList()
            }
        });
    }
}

public sealed class AssessmentSubmitHandler(
    IAssessmentService assessmentService,
    ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "assessment.submit";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var childProfileId = context.ChildProfileId
            ?? await CapabilityHandlerHelpers.ResolveChildProfileIdAsync(db, context, cancellationToken);
        if (!childProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        if (request.Parameters.ValueKind != System.Text.Json.JsonValueKind.Object ||
            !request.Parameters.TryGetProperty("answers", out var answersEl))
        {
            return new CapabilityExecutionResult
            {
                CapabilityId = CapabilityId,
                CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
                Status = CapabilityExecutionStatus.ValidationFailed,
                SpokenSummary = "Please provide all 10 check-in answers before submitting.",
                Error = new CapabilityExecutionError { Code = "ASSESSMENT_VALIDATION_FAILED", Message = "Missing answers." }
            };
        }

        List<AssessmentAnswerItem> parsedAnswers;
        try
        {
            parsedAnswers = System.Text.Json.JsonSerializer.Deserialize<List<AssessmentAnswerItem>>(
                answersEl.GetRawText(),
                new System.Text.Json.JsonSerializerOptions { PropertyNameCaseInsensitive = true }) ?? [];
        }
        catch
        {
            parsedAnswers = [];
        }

        var (response, errors) = await assessmentService.SubmitAsync(
            childProfileId.Value,
            new AssessmentSubmitRequest { Answers = parsedAnswers });

        if (response is null)
        {
            var msg = errors?.Values.SelectMany(v => v).FirstOrDefault() ?? "Unable to submit assessment.";
            return new CapabilityExecutionResult
            {
                CapabilityId = CapabilityId,
                CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
                Status = CapabilityExecutionStatus.ValidationFailed,
                SpokenSummary = msg,
                Error = new CapabilityExecutionError { Code = "ASSESSMENT_VALIDATION_FAILED", Message = msg }
            };
        }

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = "Thank you for completing your wellbeing check-in! Your reflection has been saved.",
            Data = new Dictionary<string, object?>
            {
                ["assessmentId"] = response.AssessmentId,
                ["assessmentDate"] = response.AssessmentDate,
                ["status"] = response.Status
            }
        };
    }
}

public sealed class AssessmentGetHistoryHandler(
    IAssessmentService assessmentService,
    ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "assessment.get_history";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var childProfileId = context.ChildProfileId
            ?? await CapabilityHandlerHelpers.ResolveChildProfileIdAsync(db, context, cancellationToken);
        if (!childProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        var authCheck = await StandardizedReportHelpers.VerifyAuthorizedChildAsync(
            db, context, childProfileId.Value, CapabilityId, request.CorrelationId ?? context.CorrelationId, "assessment_history", cancellationToken);
        if (authCheck.Failure is not null)
        {
            return authCheck.Failure;
        }

        var childName = authCheck.ChildName ?? "your child";
        var limit = CapabilityHandlerHelpers.GetInt(request.Parameters, "limit") ?? 5;
        var history = await assessmentService.GetHistoryAsync(childProfileId.Value, 1, Math.Clamp(limit, 1, 20));
        var isParent = string.Equals(context.Role, "Parent", StringComparison.OrdinalIgnoreCase);
        var resultState = history.TotalCount > 0 ? "Success" : "NoData";
        var latestItem = history.Assessments.FirstOrDefault();
        var spoken = history.TotalCount > 0
            ? (isParent
                ? $"{childName} has {history.TotalCount} completed wellbeing assessment(s). The most recent was on {history.Assessments[0].AssessmentDate:yyyy-MM-dd}."
                : $"You have completed {history.TotalCount} wellbeing check-in(s).")
            : (isParent
                ? $"No completed wellbeing assessments were found for {childName} yet."
                : "You haven't completed any wellbeing check-ins yet.");

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = spoken,
            Data = new Dictionary<string, object?>
            {
                ["contractVersion"] = "2.0",
                ["resultState"] = resultState,
                ["childProfileId"] = childProfileId.Value,
                ["childName"] = childName,
                ["resourceType"] = "assessment_history",
                ["reportId"] = latestItem?.Id,
                ["periodStart"] = history.Assessments.LastOrDefault()?.AssessmentDate,
                ["periodEnd"] = latestItem?.AssessmentDate,
                ["retrievedAtUtc"] = DateTime.UtcNow.ToString("O"),
                ["source"] = "AssessmentService",
                ["summary"] = spoken,
                ["metrics"] = new Dictionary<string, object?>
                {
                    ["totalCount"] = history.TotalCount,
                    ["returnedCount"] = history.Assessments.Count,
                    ["latestAssessmentDate"] = latestItem?.AssessmentDate
                },
                ["routeKey"] = isParent ? "parent_assessment_history" : "assessment",
                ["totalCount"] = history.TotalCount,
                ["items"] = history.Assessments.Select(i => new { id = i.Id, assessmentDate = i.AssessmentDate, status = i.Status, createdAt = i.CreatedAt }).ToList()
            }
        };
    }
}

public sealed class InsightsGetChildSummaryHandler(
    IWellbeingReportDataService reportDataService,
    ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "insights.get_child_summary";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var childProfileId = await CapabilityHandlerHelpers.ResolveChildProfileIdAsync(db, context, cancellationToken);
        if (!childProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        var endDate = ReportingTimeZone.GetToday();
        var period = new ReportingPeriod
        {
            StartDate = endDate.AddDays(-6),
            EndDate = endDate,
            PeriodKind = "Rolling7Days"
        };
        var data = await reportDataService.GetReportDataAsync(childProfileId.Value, period, cancellationToken);
        var wins = data is null ? [] : ChildWellbeingInsightsBuilder.BuildSmallWins(data);

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = wins.Count > 0 ? wins[0] : "Keep checking in at your own pace—every small step counts.",
            Data = new Dictionary<string, object?>
            {
                ["windowDays"] = 7,
                ["smallWins"] = wins,
                ["moodCheckIns"] = data?.DataCoverage.MoodCheckIns ?? 0,
                ["journalEntries"] = data?.DataCoverage.JournalEntries ?? 0
            }
        };
    }
}

public sealed class InsightsGetWeeklyHandler(
    IWeeklyInsightService weeklyInsightService,
    ApplicationDbContext? db = null) : ICapabilityHandler
{
    public string CapabilityId => "insights.get_weekly";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var correlationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty;
        if (!context.ChildProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, correlationId);
        }

        var authCheck = await StandardizedReportHelpers.VerifyAuthorizedChildAsync(
            db, context, context.ChildProfileId.Value, CapabilityId, correlationId, "weekly_insights", cancellationToken);
        if (authCheck.Failure is not null)
        {
            return authCheck.Failure;
        }

        var insight = await weeklyInsightService.GetOrGenerateWeeklyInsightAsync(
            context.UserId, context.ChildProfileId.Value);

        if (insight is null)
        {
            var todayPeriod = ReportingPeriod.ForCalendarWeek(ReportingTimeZone.GetToday());
            return new CapabilityExecutionResult
            {
                CapabilityId = CapabilityId,
                CorrelationId = correlationId,
                Status = CapabilityExecutionStatus.Completed,
                SpokenSummary = $"A weekly insights report has not been generated for {authCheck.ChildName ?? "your child"} for this week yet.",
                Data = new Dictionary<string, object?>
                {
                    ["contractVersion"] = "2.0",
                    ["resultState"] = "NotGenerated",
                    ["childProfileId"] = context.ChildProfileId.Value,
                    ["childName"] = authCheck.ChildName,
                    ["resourceType"] = "weekly_insights",
                    ["reportId"] = null,
                    ["periodStart"] = todayPeriod.StartDate.ToString("yyyy-MM-dd"),
                    ["periodEnd"] = todayPeriod.EndDate.ToString("yyyy-MM-dd"),
                    ["retrievedAtUtc"] = DateTime.UtcNow.ToString("O"),
                    ["source"] = "WeeklyInsightService",
                    ["summary"] = "Weekly insights report has not been generated yet.",
                    ["metrics"] = new Dictionary<string, object?>(),
                    ["routeKey"] = "parent_weekly_insights",
                    ["hasData"] = false
                }
            };
        }

        var mostCommonMood = insight.MoodCounts.Count > 0
            ? insight.MoodCounts.OrderByDescending(kv => kv.Value).First().Key
            : null;
        var resultState = insight.HasData ? "Success" : "NoData";

        WeeklyAggregationResult? prevWeekAgg = null;
        try
        {
            prevWeekAgg = await weeklyInsightService.AggregateWeekAsync(
                context.ChildProfileId.Value, insight.WeekStartDate.AddDays(-7));
        }
        catch
        {
            // Keep response resilient if previous-week comparison fails
        }

        string? prevMostCommonMood = prevWeekAgg?.MoodCounts.Count > 0
            ? prevWeekAgg.MoodCounts.OrderByDescending(kv => kv.Value).First().Key
            : null;

        var prevComparison = prevWeekAgg is not null
            ? new Dictionary<string, object?>
            {
                ["previousWeekStart"] = prevWeekAgg.WeekStartDate.ToString("yyyy-MM-dd"),
                ["previousWeekEnd"] = prevWeekAgg.WeekEndDate.ToString("yyyy-MM-dd"),
                ["previousTotalMoodCheckIns"] = prevWeekAgg.TotalMoodCheckIns,
                ["moodCheckInDelta"] = insight.TotalMoodCheckIns - prevWeekAgg.TotalMoodCheckIns,
                ["previousTotalJournalEntries"] = prevWeekAgg.TotalJournalEntries,
                ["journalEntryDelta"] = insight.TotalJournalEntries - prevWeekAgg.TotalJournalEntries,
                ["previousTotalRelaxationSessions"] = prevWeekAgg.TotalRelaxationSessions,
                ["relaxationDelta"] = insight.TotalRelaxationSessions - prevWeekAgg.TotalRelaxationSessions,
                ["previousMostCommonMood"] = prevMostCommonMood
            }
            : null;

        var comparePrevious = request.Parameters.ValueKind == System.Text.Json.JsonValueKind.Object &&
                              request.Parameters.TryGetProperty("comparePrevious", out var cpEl) &&
                              cpEl.ValueKind == System.Text.Json.JsonValueKind.True;
        var spoken = !insight.HasData
            ? $"No mood check-ins or journal entries were recorded for {insight.ChildName} between {insight.WeekStartDate:yyyy-MM-dd} and {insight.WeekEndDate:yyyy-MM-dd} yet."
            : $"I've retrieved {insight.ChildName}'s weekly insights ({insight.WeekStartDate:yyyy-MM-dd} to {insight.WeekEndDate:yyyy-MM-dd}): {insight.Summary}";
        if (comparePrevious && prevWeekAgg is not null)
        {
            var delta = insight.TotalMoodCheckIns - prevWeekAgg.TotalMoodCheckIns;
            var deltaTxt = delta > 0 ? $"+{delta}" : delta.ToString();
            spoken += $" Compared to the previous week ({prevWeekAgg.TotalMoodCheckIns} mood check-ins, most common: {prevMostCommonMood ?? "none"}), this week had {insight.TotalMoodCheckIns} ({deltaTxt}).";
        }

        var metrics = new Dictionary<string, object?>
        {
            ["totalMoodCheckIns"] = insight.TotalMoodCheckIns,
            ["totalJournalEntries"] = insight.TotalJournalEntries,
            ["totalRelaxationSessions"] = insight.TotalRelaxationSessions,
            ["mostCommonMood"] = mostCommonMood,
            ["moodCounts"] = insight.MoodCounts,
            ["journalSentimentCounts"] = insight.JournalSentimentCounts,
            ["hasData"] = insight.HasData,
            ["hasSufficientData"] = insight.HasSufficientData,
            ["isPartialWeek"] = insight.IsPartialWeek
        };

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = correlationId,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = spoken,
            Data = new Dictionary<string, object?>
            {
                ["contractVersion"] = "2.0",
                ["resultState"] = resultState,
                ["childProfileId"] = context.ChildProfileId.Value,
                ["childName"] = insight.ChildName,
                ["resourceType"] = "weekly_insights",
                ["reportId"] = insight.ReportId,
                ["periodStart"] = insight.WeekStartDate.ToString("yyyy-MM-dd"),
                ["periodEnd"] = insight.WeekEndDate.ToString("yyyy-MM-dd"),
                ["weekStartDate"] = insight.WeekStartDate.ToString("yyyy-MM-dd"),
                ["weekEndDate"] = insight.WeekEndDate.ToString("yyyy-MM-dd"),
                ["hasData"] = insight.HasData,
                ["hasSufficientData"] = insight.HasSufficientData,
                ["isPartialWeek"] = insight.IsPartialWeek,
                ["totalMoodCheckIns"] = insight.TotalMoodCheckIns,
                ["totalJournalEntries"] = insight.TotalJournalEntries,
                ["totalRelaxationSessions"] = insight.TotalRelaxationSessions,
                ["mostCommonMood"] = mostCommonMood,
                ["moodCounts"] = insight.MoodCounts,
                ["journalSentimentCounts"] = insight.JournalSentimentCounts,
                ["summary"] = insight.Summary,
                ["observations"] = insight.Observations,
                ["areasForSupport"] = insight.AreasForSupport,
                ["recommendations"] = insight.Recommendations.Select(r => new { activity = r.Activity, reason = r.Reason, activityUrl = r.ActivityUrl }).ToList(),
                ["findings"] = insight.Findings.Select(f => new
                {
                    id = f.Id,
                    category = f.Category.ToString(),
                    title = f.Title,
                    observation = f.Observation,
                    interpretation = f.Interpretation,
                    evidenceStrength = f.EvidenceStrength.ToString(),
                    recommendation = f.Recommendation
                }).ToList(),
                ["dataLimitations"] = insight.DataLimitations,
                ["previousWeekComparison"] = prevComparison,
                ["metrics"] = metrics,
                ["routeKey"] = "parent_weekly_insights",
                ["retrievedAtUtc"] = DateTime.UtcNow.ToString("O"),
                ["source"] = "WeeklyInsightService"
            }
        };
    }
}

public sealed class InsightsGetDailySummaryHandler(
    IDailyWellbeingAnalysisService dailyService,
    ApplicationDbContext? db = null) : ICapabilityHandler
{
    public string CapabilityId => "insights.get_daily_summary";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var correlationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty;
        if (!context.ChildProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, correlationId);
        }

        var authCheck = await StandardizedReportHelpers.VerifyAuthorizedChildAsync(
            db, context, context.ChildProfileId.Value, CapabilityId, correlationId, "daily_summary", cancellationToken);
        if (authCheck.Failure is not null)
        {
            return authCheck.Failure;
        }

        DateOnly? reportDate = null;
        var rawDate = CapabilityHandlerHelpers.GetString(request.Parameters, "date");
        if (!string.IsNullOrWhiteSpace(rawDate))
        {
            if (!DateOnly.TryParse(rawDate, out var parsed))
            {
                return new CapabilityExecutionResult
                {
                    CapabilityId = CapabilityId,
                    CorrelationId = correlationId,
                    Status = CapabilityExecutionStatus.ValidationFailed,
                    SpokenSummary = "Please provide a valid date in YYYY-MM-DD format.",
                    Error = new CapabilityExecutionError { Code = "INVALID_DATE", Message = "Invalid date format." }
                };
            }
            reportDate = parsed;
        }

        var report = await dailyService.GetParentDailyReportAsync(
            context.UserId, context.ChildProfileId.Value, reportDate, cancellationToken: cancellationToken);

        var summaryText = report?.ParentSummary?.Summary;
        var hasSummary = !string.IsNullOrWhiteSpace(summaryText);
        var resultState = report is null ? "NotGenerated" : hasSummary ? "Success" : "NoData";
        var targetDateStr = (report?.ReportDate ?? reportDate ?? ReportingTimeZone.GetToday()).ToString("yyyy-MM-dd");

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = correlationId,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = hasSummary
                ? $"Daily summary for {report!.ReportDate:yyyy-MM-dd}: {summaryText}"
                : $"No daily wellbeing summary has been generated for {authCheck.ChildName ?? "your child"} on {targetDateStr} yet.",
            Data = new Dictionary<string, object?>
            {
                ["contractVersion"] = "2.0",
                ["resultState"] = resultState,
                ["childProfileId"] = context.ChildProfileId.Value,
                ["childName"] = authCheck.ChildName,
                ["resourceType"] = "daily_summary",
                ["reportId"] = null,
                ["periodStart"] = targetDateStr,
                ["periodEnd"] = targetDateStr,
                ["hasReport"] = report is not null,
                ["reportDate"] = report?.ReportDate.ToString("yyyy-MM-dd"),
                ["summary"] = summaryText,
                ["metrics"] = new Dictionary<string, object?>
                {
                    ["hasReport"] = report is not null
                },
                ["routeKey"] = "parent_daily_summary",
                ["retrievedAtUtc"] = DateTime.UtcNow.ToString("O"),
                ["source"] = "DailyWellbeingAnalysisService"
            }
        };
    }
}

public sealed class MoodGetTrendsHandler(
    IWellbeingReportDataService reportDataService,
    ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "mood.get_trends";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var correlationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty;
        var childProfileId = context.ChildProfileId
            ?? await CapabilityHandlerHelpers.ResolveChildProfileIdAsync(db, context, cancellationToken);
        if (!childProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, correlationId);
        }

        var authCheck = await StandardizedReportHelpers.VerifyAuthorizedChildAsync(
            db, context, childProfileId.Value, CapabilityId, correlationId, "mood_trends", cancellationToken);
        if (authCheck.Failure is not null)
        {
            return authCheck.Failure;
        }

        var endDate = ReportingTimeZone.GetToday();
        var period = new ReportingPeriod
        {
            StartDate = endDate.AddDays(-6),
            EndDate = endDate,
            PeriodKind = "Rolling7Days"
        };

        var data = string.Equals(context.Role, "Parent", StringComparison.OrdinalIgnoreCase)
            ? await reportDataService.GetParentReportDataAsync(context.UserId, childProfileId.Value, period, cancellationToken)
            : await reportDataService.GetReportDataAsync(childProfileId.Value, period, cancellationToken);

        if (data is null)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, correlationId);
        }

        var moodCounts = data.Mood.CategoryCounts;
        var mostCommon = moodCounts.Count > 0
            ? moodCounts.OrderByDescending(kv => kv.Value).First()
            : default;
        var hasData = data.Mood.TotalCheckIns > 0;
        var childName = data.ChildProfile.ChildName;
        var summary = hasData
            ? $"{childName} recorded {data.Mood.TotalCheckIns} mood check-in(s) over the last 7 days, with {mostCommon.Key} ({mostCommon.Value}) being the most common."
            : $"No mood check-ins were recorded for {childName} over the last 7 days.";

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = correlationId,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = summary,
            Data = new Dictionary<string, object?>
            {
                ["contractVersion"] = "2.0",
                ["resultState"] = hasData ? "Success" : "NoData",
                ["childProfileId"] = childProfileId.Value,
                ["childName"] = childName,
                ["resourceType"] = "mood_trends",
                ["reportId"] = null,
                ["periodStart"] = period.StartDate.ToString("yyyy-MM-dd"),
                ["periodEnd"] = period.EndDate.ToString("yyyy-MM-dd"),
                ["totalCheckIns"] = data.Mood.TotalCheckIns,
                ["mostCommonMood"] = hasData ? mostCommon.Key : null,
                ["moodCounts"] = moodCounts,
                ["summary"] = summary,
                ["metrics"] = new Dictionary<string, object?>
                {
                    ["totalCheckIns"] = data.Mood.TotalCheckIns,
                    ["mostCommonMood"] = hasData ? mostCommon.Key : null,
                    ["moodCounts"] = moodCounts
                },
                ["routeKey"] = string.Equals(context.Role, "Parent", StringComparison.OrdinalIgnoreCase) ? "parent_weekly_insights" : "mood",
                ["retrievedAtUtc"] = DateTime.UtcNow.ToString("O"),
                ["source"] = "WellbeingReportDataService"
            }
        };
    }
}

public sealed class ReportsGetLatestHandler(
    IWellbeingReportDataService reportDataService,
    ApplicationDbContext? db = null) : ICapabilityHandler
{
    public string CapabilityId => "reports.get_latest";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var correlationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty;
        if (!context.ChildProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, correlationId);
        }

        var authCheck = await StandardizedReportHelpers.VerifyAuthorizedChildAsync(
            db, context, context.ChildProfileId.Value, CapabilityId, correlationId, "latest_reports", cancellationToken);
        if (authCheck.Failure is not null)
        {
            return authCheck.Failure;
        }

        var endDate = ReportingTimeZone.GetToday();
        var period = new ReportingPeriod
        {
            StartDate = endDate.AddDays(-6),
            EndDate = endDate,
            PeriodKind = "Rolling7Days"
        };
        var data = await reportDataService.GetParentReportDataAsync(
            context.UserId, context.ChildProfileId.Value, period, cancellationToken);

        if (data is null)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, correlationId);
        }

        Models.AIReport? latestAiReport = null;
        if (db is not null)
        {
            latestAiReport = await db.AIReports
                .AsNoTracking()
                .Include(r => r.Assessment)
                .Where(r => r.Assessment.ChildProfileId == context.ChildProfileId.Value)
                .OrderByDescending(r => r.GeneratedAt)
                .FirstOrDefaultAsync(cancellationToken);
        }

        var mostCommonMood = data.Mood.CategoryCounts.Count > 0
            ? data.Mood.CategoryCounts.OrderByDescending(kv => kv.Value).First().Key
            : null;
        var hasAnyData = data.DataCoverage.MoodCheckIns > 0 ||
                         data.DataCoverage.Assessments > 0 ||
                         data.DataCoverage.RelaxationSessions > 0 ||
                         latestAiReport is not null;
        var childName = data.ChildProfile.ChildName;
        var summaryText = latestAiReport?.Summary ?? (hasAnyData
            ? $"Rolling 7-day report for {childName}: {data.DataCoverage.MoodCheckIns} mood check-in(s) and {data.DataCoverage.Assessments} assessment(s)."
            : $"No recent wellbeing report data was found for {childName} in the last 7 days.");

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = correlationId,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = summaryText,
            Data = new Dictionary<string, object?>
            {
                ["contractVersion"] = "2.0",
                ["resultState"] = hasAnyData ? "Success" : "NoData",
                ["childProfileId"] = context.ChildProfileId.Value,
                ["childName"] = childName,
                ["resourceType"] = "latest_reports",
                ["reportId"] = latestAiReport?.Id,
                ["periodStart"] = period.StartDate.ToString("yyyy-MM-dd"),
                ["periodEnd"] = period.EndDate.ToString("yyyy-MM-dd"),
                ["windowDays"] = 7,
                ["moodCheckIns"] = data.DataCoverage.MoodCheckIns,
                ["mostCommonMood"] = mostCommonMood,
                ["moodCounts"] = data.Mood.CategoryCounts,
                ["journalEntriesCount"] = data.DataCoverage.JournalEntries,
                ["assessmentsCount"] = data.DataCoverage.Assessments,
                ["relaxationSessions"] = data.DataCoverage.RelaxationSessions,
                ["assessmentOverallPattern"] = latestAiReport?.OverallPattern,
                ["strengths"] = latestAiReport?.Strengths,
                ["areasOfConcern"] = latestAiReport?.AreasOfConcern,
                ["suggestions"] = latestAiReport?.Suggestions,
                ["summary"] = summaryText,
                ["metrics"] = new Dictionary<string, object?>
                {
                    ["windowDays"] = 7,
                    ["moodCheckIns"] = data.DataCoverage.MoodCheckIns,
                    ["mostCommonMood"] = mostCommonMood,
                    ["moodCounts"] = data.Mood.CategoryCounts,
                    ["journalEntriesCount"] = data.DataCoverage.JournalEntries,
                    ["assessmentsCount"] = data.DataCoverage.Assessments,
                    ["relaxationSessions"] = data.DataCoverage.RelaxationSessions
                },
                ["routeKey"] = "parent_report",
                ["retrievedAtUtc"] = DateTime.UtcNow.ToString("O"),
                ["source"] = latestAiReport is not null ? "AIReport+WellbeingReportDataService" : "WellbeingReportDataService"
            }
        };
    }
}

internal static class StandardizedReportHelpers
{
    public static async Task<(string? ChildName, CapabilityExecutionResult? Failure)> VerifyAuthorizedChildAsync(
        ApplicationDbContext? db,
        CapabilityExecutionContext context,
        int childProfileId,
        string capabilityId,
        string? correlationId,
        string resourceType,
        CancellationToken cancellationToken)
    {
        if (db is null) return (null, null);

        var child = await db.ChildProfiles
            .AsNoTracking()
            .Where(c => c.Id == childProfileId)
            .Select(c => new { c.Id, c.ChildName, c.ParentUserId, c.ChildUserId })
            .FirstOrDefaultAsync(cancellationToken);

        if (child is null)
        {
            return (null, new CapabilityExecutionResult
            {
                CapabilityId = capabilityId,
                CorrelationId = correlationId ?? string.Empty,
                Status = CapabilityExecutionStatus.Rejected,
                SpokenSummary = "That child profile was not found.",
                Error = new CapabilityExecutionError { Code = "CHILD_PROFILE_NOT_FOUND", Message = "Child profile not found." },
                Data = new Dictionary<string, object?>
                {
                    ["contractVersion"] = "2.0",
                    ["resultState"] = "InvalidChild",
                    ["childProfileId"] = childProfileId,
                    ["resourceType"] = resourceType,
                    ["retrievedAtUtc"] = DateTime.UtcNow.ToString("O")
                }
            });
        }

        var authorized = string.Equals(context.Role, "Parent", StringComparison.OrdinalIgnoreCase)
            ? string.Equals(child.ParentUserId, context.UserId, StringComparison.Ordinal)
            : string.Equals(child.ChildUserId, context.UserId, StringComparison.Ordinal);

        if (!authorized)
        {
            return (null, new CapabilityExecutionResult
            {
                CapabilityId = capabilityId,
                CorrelationId = correlationId ?? string.Empty,
                Status = CapabilityExecutionStatus.Rejected,
                SpokenSummary = "You are not authorized to access that child's data.",
                Error = new CapabilityExecutionError { Code = "UNAUTHORIZED", Message = "Unauthorized child profile access." },
                Data = new Dictionary<string, object?>
                {
                    ["contractVersion"] = "2.0",
                    ["resultState"] = "Unauthorized",
                    ["childProfileId"] = childProfileId,
                    ["resourceType"] = resourceType,
                    ["retrievedAtUtc"] = DateTime.UtcNow.ToString("O")
                }
            });
        }

        return (child.ChildName, null);
    }
}

public sealed class ParentGetLinkedChildrenHandler(IParentActivityService parentActivityService) : ICapabilityHandler
{
    public string CapabilityId => "parent.get_linked_children";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var children = await parentActivityService.GetChildrenForParentAsync(context.UserId);
        var items = children.Select(c => new
        {
            childProfileId = c.Id,
            childName = c.ChildName,
            gradeOrAgeGroup = c.GradeOrAgeGroup
        }).ToList();

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = $"You have {items.Count} linked child profile(s).",
            Data = new Dictionary<string, object?> { ["count"] = items.Count, ["children"] = items }
        };
    }
}

public sealed class ParentGetChildSummaryHandler(IParentActivityService parentActivityService) : ICapabilityHandler
{
    public string CapabilityId => "parent.get_child_summary";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        if (!context.ChildProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        var activity = await parentActivityService.GetDailyActivityAsync(
            context.UserId, context.ChildProfileId.Value, null);

        if (activity is null)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = $"{activity.ChildName} has {activity.MoodEntries.Count} mood check-in(s) today.",
            Data = new Dictionary<string, object?>
            {
                ["childProfileId"] = context.ChildProfileId.Value,
                ["childName"] = activity.ChildName,
                ["moodCount"] = activity.MoodEntries.Count,
                ["hasAssessment"] = activity.LatestAssessment is not null,
                ["journalSubmitted"] = activity.Journal is not null
            }
        };
    }
}

public sealed class ProfileGetCurrentHandler(ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "profile.get_current";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var user = await db.Users
            .AsNoTracking()
            .Where(u => u.Id == context.UserId)
            .Select(u => new { u.Id, u.FullName })
            .FirstOrDefaultAsync(cancellationToken);

        if (user is null)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        var childProfileId = context.ChildProfileId;
        if (!childProfileId.HasValue && string.Equals(context.Role, "Child", StringComparison.OrdinalIgnoreCase))
        {
            childProfileId = await CapabilityHandlerHelpers.ResolveChildProfileIdAsync(db, context, cancellationToken);
        }

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = $"Signed in as {user.FullName} ({context.Role}).",
            Data = new Dictionary<string, object?>
            {
                ["userId"] = user.Id,
                ["fullName"] = user.FullName,
                ["role"] = context.Role,
                ["childProfileId"] = childProfileId
            }
        };
    }
}

public sealed class ActionPlanCreateHandler(
    IActionPlanService actionPlanService,
    ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "action_plan.create";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        if (!context.ChildProfileId.HasValue)
        {
            return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
        }

        var authCheck = await StandardizedReportHelpers.VerifyAuthorizedChildAsync(
            db, context, context.ChildProfileId.Value, CapabilityId,
            request.CorrelationId ?? context.CorrelationId ?? string.Empty, "action_plan", cancellationToken);
        if (authCheck.Failure is not null)
        {
            return authCheck.Failure;
        }

        var title = CapabilityHandlerHelpers.GetString(request.Parameters, "title")?.Trim() ?? string.Empty;
        if (string.IsNullOrWhiteSpace(title))
        {
            return new CapabilityExecutionResult
            {
                CapabilityId = CapabilityId,
                CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
                Status = CapabilityExecutionStatus.ValidationFailed,
                SpokenSummary = "Please share a title for the wellbeing action plan.",
                Error = new CapabilityExecutionError { Code = "VALIDATION_FAILED", Message = "Title is required." }
            };
        }

        var description = CapabilityHandlerHelpers.GetString(request.Parameters, "description")?.Trim() ?? title;
        var goal = CapabilityHandlerHelpers.GetString(request.Parameters, "goal")?.Trim() ?? string.Empty;

        var plan = await actionPlanService.CreatePlanAsync(context.UserId, new CreateActionPlanRequest
        {
            ChildProfileId = context.ChildProfileId.Value,
            Title = title,
            Description = description,
            Goal = goal,
            Items = [new CreateActionItemRequest { Title = title, Description = description }]
        }, cancellationToken);

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = $"Created action plan \"{plan.Title}\" for {plan.ChildName}.",
            Data = new Dictionary<string, object?>
            {
                ["planId"] = plan.Id,
                ["title"] = plan.Title,
                ["childProfileId"] = plan.ChildProfileId,
                ["childName"] = plan.ChildName
            }
        };
    }
}

public sealed class MemoryListHandler(
    IAIMemoryService memoryService,
    ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "memory.list";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        List<AIMemoryItem> items;
        if (string.Equals(context.Role, "Parent", StringComparison.OrdinalIgnoreCase))
        {
            items = await memoryService.GetParentMemoriesAsync(context.UserId, cancellationToken);
        }
        else
        {
            var cpId = context.ChildProfileId ?? await CapabilityHandlerHelpers.ResolveChildProfileIdAsync(db, context, cancellationToken);
            if (!cpId.HasValue)
            {
                return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
            }
            items = await memoryService.GetChildMemoriesAsync(cpId.Value, cancellationToken);
        }

        var projected = items.Select(m => new
        {
            id = m.Id,
            category = m.Category,
            key = m.Key,
            value = m.Value,
            confidence = m.Confidence
        }).ToList();

        var spoken = projected.Count == 0
            ? "I don't have any saved preferences or memories for you right now."
            : $"Here is what I remember: {string.Join("; ", projected.Take(5).Select(m => m.value))}.";

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = CapabilityExecutionStatus.Completed,
            SpokenSummary = spoken,
            Data = new Dictionary<string, object?>
            {
                ["count"] = projected.Count,
                ["items"] = projected
            }
        };
    }
}

public sealed class MemoryDeleteHandler(
    IAIMemoryService memoryService,
    ApplicationDbContext db) : ICapabilityHandler
{
    public string CapabilityId => "memory.delete";

    public async Task<CapabilityExecutionResult> ExecuteAsync(
        CapabilityExecutionRequest request,
        CapabilityExecutionContext context,
        CancellationToken cancellationToken = default)
    {
        var memoryId = CapabilityHandlerHelpers.GetInt(request.Parameters, "memoryId");
        var query = CapabilityHandlerHelpers.GetString(request.Parameters, "query")?.Trim();
        var isParent = string.Equals(context.Role, "Parent", StringComparison.OrdinalIgnoreCase);

        int? childProfileId = null;
        if (!isParent)
        {
            childProfileId = context.ChildProfileId ?? await CapabilityHandlerHelpers.ResolveChildProfileIdAsync(db, context, cancellationToken);
            if (!childProfileId.HasValue)
            {
                return CapabilityHandlerHelpers.ChildNotFound(CapabilityId, request.CorrelationId ?? context.CorrelationId);
            }
        }

        if (!memoryId.HasValue)
        {
            var items = isParent
                ? await memoryService.GetParentMemoriesAsync(context.UserId, cancellationToken)
                : await memoryService.GetChildMemoriesAsync(childProfileId!.Value, cancellationToken);
            var match = string.IsNullOrWhiteSpace(query)
                ? items.FirstOrDefault()
                : items.FirstOrDefault(m => m.Value.Contains(query, StringComparison.OrdinalIgnoreCase) || m.Key.Contains(query, StringComparison.OrdinalIgnoreCase));
            memoryId = match?.Id;
        }

        if (!memoryId.HasValue)
        {
            return new CapabilityExecutionResult
            {
                CapabilityId = CapabilityId,
                CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
                Status = CapabilityExecutionStatus.ValidationFailed,
                SpokenSummary = "I couldn't find a matching saved memory to forget.",
                Error = new CapabilityExecutionError { Code = "MEMORY_NOT_FOUND", Message = "No matching memory item found." }
            };
        }

        var deleted = isParent
            ? await memoryService.DeleteParentMemoryAsync(context.UserId, memoryId.Value, cancellationToken)
            : await memoryService.DeleteChildMemoryAsync(childProfileId!.Value, memoryId.Value, cancellationToken);

        return new CapabilityExecutionResult
        {
            CapabilityId = CapabilityId,
            CorrelationId = request.CorrelationId ?? context.CorrelationId ?? string.Empty,
            Status = deleted ? CapabilityExecutionStatus.Completed : CapabilityExecutionStatus.ValidationFailed,
            SpokenSummary = deleted ? "Done — I've forgotten that memory." : "I couldn't remove that saved memory.",
            Data = new Dictionary<string, object?>
            {
                ["deleted"] = deleted,
                ["memoryId"] = memoryId.Value
            }
        };
    }
}
