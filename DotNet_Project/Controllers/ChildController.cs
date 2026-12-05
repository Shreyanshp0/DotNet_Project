using DotNet_Project.Data;
using DotNet_Project.DTOs;
using DotNet_Project.Models;
using DotNet_Project.Services;
using DotNet_Project.ViewModels;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;

namespace DotNet_Project.Controllers;

[Authorize(Roles = "Child")]
public class ChildController(
    ApplicationDbContext db,
    UserManager<ApplicationUser> userManager,
    ISupportRequestService? supportRequestService = null,
    IDailyWellbeingAnalysisService? dailyAnalysisService = null,
    IWellbeingReportDataService? reportDataService = null,
    IAIReportValidationService? aiValidationService = null,
    IEmotionalMemoryService? emotionalMemoryService = null) : Controller
{
    public async Task<IActionResult> Index()
    {
        var profile = await User.GetCurrentChildProfileAsync(db, userManager);
        if (profile is null) return Forbid();

        var today = ReportingTimeZone.GetToday();
        var period = ReportingPeriod.ForSingleDay(today);
        var startUtc = period.StartUtcInclusive;
        var endExclusiveUtc = period.EndUtcExclusive;

        var todayMoodCount = await db.MoodEntries
            .CountAsync(m => m.ChildProfileId == profile.Id && m.CreatedAt >= startUtc && m.CreatedAt < endExclusiveUtc);

        var journalSubmittedToday = await db.JournalEntries
            .AnyAsync(j => j.ChildProfileId == profile.Id && j.EntryDate == today);

        var lastAssessment = await db.Assessments
            .Where(a => a.ChildProfileId == profile.Id && a.Status == "Submitted")
            .OrderByDescending(a => a.AssessmentDate)
            .FirstOrDefaultAsync();

        var progressCount = (todayMoodCount > 0 ? 1 : 0) + (journalSubmittedToday ? 1 : 0);

        ViewBag.RecentRelaxation = await db.ExerciseSessions
            .Where(s => s.ChildProfileId == profile.Id && s.WasCompleted)
            .OrderByDescending(s => s.CompletedAt)
            .Take(3)
            .ToListAsync();

        if (supportRequestService is not null)
        {
            ViewBag.SupportRequests = await supportRequestService.GetForChildAsync(profile.ChildUserId);
        }

        var model = new ChildDashboardDto
        {
            ChildProfileId = profile.Id,
            ChildName = profile.ChildName,
            TodayMoodCount = todayMoodCount,
            JournalSubmittedToday = journalSubmittedToday,
            LastAssessmentDate = lastAssessment?.AssessmentDate.ToString("MMMM dd, yyyy"),
            DailyProgressCount = progressCount,
            DailyProgressTotal = 2
        };

        return View("~/Views/Child/Index.cshtml", model);
    }

    public IActionResult MoodCheckIn() => View("~/Views/Child/MoodCheckIn.cshtml");

    [HttpGet("/Child/Mood")]
    public IActionResult Mood() => MoodCheckIn();

    public async Task<IActionResult> Assessment([FromServices] DotNet_Project.Services.IGeminiAiService geminiService)
    {
        var profile = await User.GetCurrentChildProfileAsync(db, userManager);
        if (profile is null) return Forbid();

        var questions = await geminiService.GenerateQuestionsAsync(profile);
        return View("~/Views/Child/Assessment.cshtml", questions);
    }

    public IActionResult Journal() => View("~/Views/Child/Journal.cshtml");

    public async Task<IActionResult> JournalHistory()
    {
        var profile = await User.GetCurrentChildProfileAsync(db, userManager);
        if (profile is not null)
        {
            ViewBag.Entries = await db.JournalEntries
                .Where(j => j.ChildProfileId == profile.Id)
                .OrderByDescending(j => j.EntryDate)
                .ToListAsync();
        }
        return View("~/Views/Child/JournalHistory.cshtml");
    }

    public IActionResult Buddy() => View("~/Views/Child/Buddy.cshtml");

    public IActionResult VoiceBuddy() => View("~/Views/Child/VoiceBuddy.cshtml");

    public async Task<IActionResult> EmotionalMemory(int page = 1)
    {
        var profile = await User.GetCurrentChildProfileAsync(db, userManager);
        if (profile is null) return Forbid();

        var snapshot = emotionalMemoryService is null
            ? new EmotionalMemorySnapshot()
            : await emotionalMemoryService.GetSnapshotAsync(profile.Id, page: page);
        ViewBag.ChildAssented = profile.EmotionalMemoryChildAssentedAtUtc.HasValue;
        ViewBag.ParentConsented = profile.EmotionalMemoryParentConsentedAtUtc.HasValue;
        return View("~/Views/Child/EmotionalMemory.cshtml", snapshot);
    }

    [HttpPost, ValidateAntiForgeryToken]
    public async Task<IActionResult> SetEmotionalMemoryConsent(bool enabled)
    {
        var profile = await User.GetCurrentChildProfileAsync(db, userManager);
        if (profile is null || emotionalMemoryService is null) return Forbid();

        await emotionalMemoryService.SetConsentAsync(profile.Id, childConsent: true, enabled);
        TempData["EmotionalMemoryMessage"] = enabled
            ? "Your choice is saved. Memory turns on only when your parent or guardian also agrees."
            : "Emotional memory is off, and saved voice observations were deleted.";
        return RedirectToAction(nameof(EmotionalMemory));
    }

    [HttpPost, ValidateAntiForgeryToken]
    public async Task<IActionResult> DeleteVoiceObservation(int observationId)
    {
        var profile = await User.GetCurrentChildProfileAsync(db, userManager);
        if (profile is null || emotionalMemoryService is null) return Forbid();

        var deleted = await emotionalMemoryService.DeleteVoiceObservationAsync(profile.Id, observationId);
        TempData["EmotionalMemoryMessage"] = deleted
            ? "That voice observation was deleted."
            : "That voice observation could not be found.";
        return RedirectToAction(nameof(EmotionalMemory));
    }

    public IActionResult Relaxation() => View("~/Views/Child/Relaxation.cshtml");

    public IActionResult Breathing() => View("~/Views/Child/Breathing.cshtml");

    public IActionResult Grounding() => View("~/Views/Child/Grounding.cshtml");

    public IActionResult Affirmations() => View("~/Views/Child/Affirmations.cshtml");

    [HttpGet("/Child/Insights")]
    public Task<IActionResult> Insights(string? date = null) => DailyInsights(date);

    [HttpGet]
    public async Task<IActionResult> DailyInsights(string? date = null)
    {
        var profile = await User.GetCurrentChildProfileAsync(db, userManager);
        if (profile is null) return Forbid();

        DateOnly? parsedDate = null;
        if (!string.IsNullOrWhiteSpace(date) && DateOnly.TryParse(date, out var d))
        {
            parsedDate = d;
        }

        var result = dailyAnalysisService is not null
            ? await dailyAnalysisService.GetOrGenerateDailyReportAsync(profile.Id, parsedDate)
            : null;
        var history = dailyAnalysisService is not null
            ? await dailyAnalysisService.GetChildHistoryAsync(profile.Id)
            : new List<ChildDailyReportHistoryItem>();

        var themes = new List<string>();
        if (result?.EvidenceSnapshot is not null)
        {
            themes.AddRange(result.EvidenceSnapshot.MoodDistribution.Select(kv => $"{kv.Key} ({kv.Value})"));
            themes.AddRange(result.EvidenceSnapshot.EmotionIndicatorCounts.Select(kv => $"{kv.Key} ({kv.Value})"));
        }

        var reportDate = result?.ReportDate ?? parsedDate ?? ReportingTimeZone.GetToday();
        var rollingPeriod = ReportingPeriod.ForRollingSevenDays(reportDate);
        var dataSvc = reportDataService ?? new WellbeingReportDataService(db);
        var validationSvc = aiValidationService ?? new AIReportValidationService();
        var reportData = await dataSvc.GetReportDataAsync(profile.Id, rollingPeriod);
        var profileSummary = ChildProfilePolicy.BuildSummary(profile, reportDate);

        var moodTimeline = reportData?.EvidenceRecords
            .Where(r => r.SourceType == EvidenceSourceType.MoodEntry)
            .OrderByDescending(r => r.Date)
            .ToList() ?? [];

        var findings = reportData is not null
            ? validationSvc.BuildDeterministicFindings(reportData)
            : [];

        var smallWins = reportData is not null
            ? ChildWellbeingInsightsBuilder.BuildSmallWins(reportData)
            : [];

        var helpfulActivities = reportData is not null
            ? ChildWellbeingInsightsBuilder.BuildHelpfulActivities(reportData)
            : [];

        var vm = new ChildDailyInsightsViewModel
        {
            ChildName = profile.ChildName,
            ReportDate = reportDate,
            ContextStartDate = rollingPeriod.StartDate,
            ContextEndDate = rollingPeriod.EndDate,
            ProfileSummary = profileSummary,
            GenerationStatus = result?.GenerationStatus ?? DailyReportStatuses.Failed,
            GeneratedAt = result?.GeneratedAt,
            Report = result?.ChildReport,
            DataCoverage = reportData?.DataCoverage ?? new WellbeingDataCoverage(),
            MoodCounts = reportData?.Mood.CategoryCounts ?? new Dictionary<string, int>(),
            MoodTimeline = moodTimeline,
            Findings = findings,
            SmallWins = smallWins,
            HelpfulActivities = helpfulActivities,
            EmotionThemes = themes.Take(6).ToList(),
            History = history,
            StatusMessage = TempData["DailyInsightMessage"] as string
        };

        return View("~/Views/Child/DailyInsights.cshtml", vm);
    }

    [HttpPost, ValidateAntiForgeryToken]
    public async Task<IActionResult> RegenerateDailyInsights(string? date = null)
    {
        var profile = await User.GetCurrentChildProfileAsync(db, userManager);
        if (profile is null) return Forbid();

        DateOnly? parsedDate = null;
        if (!string.IsNullOrWhiteSpace(date) && DateOnly.TryParse(date, out var d))
        {
            parsedDate = d;
        }

        if (dailyAnalysisService is not null)
        {
            var res = await dailyAnalysisService.GetOrGenerateDailyReportAsync(profile.Id, parsedDate, forceRegenerate: true);
            if (res?.CooldownActive == true)
            {
                TempData["DailyInsightMessage"] = $"Please wait {res.CooldownRemainingSeconds} seconds before refreshing again.";
            }
        }

        return RedirectToAction(nameof(DailyInsights), new { date });
    }

    [HttpPost, ValidateAntiForgeryToken]
    public async Task<IActionResult> CreateSupportRequest(string? reason, string? message)
    {
        var userId = userManager.GetUserId(User);
        if (string.IsNullOrEmpty(userId) || supportRequestService is null)
        {
            return Forbid();
        }

        var (created, isDuplicate, error) = await supportRequestService.CreateAsync(userId, reason, message);
        if (error is not null || created is null)
        {
            TempData["SupportError"] = error ?? "Unable to save your support request right now.";
        }
        else if (isDuplicate)
        {
            TempData["SupportSuccess"] = "Your support request is already saved for your parent to see on their dashboard.";
        }
        else
        {
            TempData["SupportSuccess"] = "Your support request has been saved. Your parent will see it on their dashboard when they sign in.";
        }

        return RedirectToAction(nameof(Index));
    }
}
