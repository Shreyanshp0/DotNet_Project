using DotNet_Project.Configuration;
using DotNet_Project.Data;
using DotNet_Project.Filters;
using DotNet_Project.Models;
using DotNet_Project.Services;
using DotNet_Project.Services.Capabilities;
using DotNet_Project.Services.Voice;
using Microsoft.AspNetCore.Identity;
using Microsoft.EntityFrameworkCore;

LoadDotEnv();

var builder = WebApplication.CreateBuilder(args);
builder.Configuration.AddEnvironmentVariables();

builder.Services.AddDbContext<ApplicationDbContext>((sp, options) =>
{
    var config = sp.GetRequiredService<IConfiguration>();
    var connectionString = config.GetConnectionString("DefaultConnection")
        ?? "Data Source=mindcare.db";
    var dbProvider = config.GetValue<string>("DatabaseProvider")
        ?? (connectionString.StartsWith("Data Source=", StringComparison.OrdinalIgnoreCase) ? "Sqlite" : "MySql");

    if (dbProvider.Equals("Sqlite", StringComparison.OrdinalIgnoreCase))
    {
        options.UseSqlite(connectionString);
    }
    else
    {
        options.UseMySql(connectionString, new MySqlServerVersion(new Version(8, 4, 0)));
    }
});

builder.Services.AddIdentity<ApplicationUser, IdentityRole>(options =>
    {
        options.User.RequireUniqueEmail = true;
        options.Password.RequiredLength = 8;
        options.Password.RequireDigit = true;
        options.Password.RequireUppercase = true;
        options.Password.RequireLowercase = true;
        options.Password.RequireNonAlphanumeric = true;
        options.Lockout.MaxFailedAccessAttempts = 5;
        options.Lockout.DefaultLockoutTimeSpan = TimeSpan.FromMinutes(10);
    })
    .AddEntityFrameworkStores<ApplicationDbContext>()
    .AddDefaultTokenProviders();

builder.Services.ConfigureApplicationCookie(options =>
{
    options.Cookie.Name = "MindCare.Auth";
    options.Cookie.HttpOnly = true;
    options.Cookie.SecurePolicy = builder.Environment.IsProduction()
        ? CookieSecurePolicy.Always
        : CookieSecurePolicy.SameAsRequest;
    options.Cookie.SameSite = SameSiteMode.Lax;
    options.LoginPath = "/Account/Login";
    options.AccessDeniedPath = "/Account/AccessDenied";
    options.SlidingExpiration = true;
    options.ExpireTimeSpan = TimeSpan.FromHours(8);

    options.Events.OnRedirectToLogin = ctx =>
    {
        if (ctx.Request.Path.StartsWithSegments("/api"))
        {
            ctx.Response.StatusCode = StatusCodes.Status401Unauthorized;
            return Task.CompletedTask;
        }
        ctx.Response.Redirect(ctx.RedirectUri);
        return Task.CompletedTask;
    };

    options.Events.OnRedirectToAccessDenied = ctx =>
    {
        if (ctx.Request.Path.StartsWithSegments("/api"))
        {
            ctx.Response.StatusCode = StatusCodes.Status403Forbidden;
            return Task.CompletedTask;
        }
        ctx.Response.Redirect(ctx.RedirectUri);
        return Task.CompletedTask;
    };
});

builder.Services.AddAntiforgery(options =>
{
    options.HeaderName = "X-CSRF-TOKEN";
});

builder.Services.AddAuthorization();
builder.Services.AddScoped<MustChangePasswordFilter>();
builder.Services.AddControllersWithViews(options =>
{
    options.Filters.AddService<MustChangePasswordFilter>();
});
builder.Services.AddHttpClient();

// Register application domain services
builder.Services.AddScoped<IGeminiAiService, GeminiAiService>();
builder.Services.AddScoped<IAIReportService, AIReportService>();
builder.Services.AddScoped<IMoodService, MoodService>();
builder.Services.AddScoped<IJournalService, JournalService>();
builder.Services.AddScoped<IJournalSentimentService, JournalSentimentService>();
builder.Services.AddScoped<IWeeklyInsightService, WeeklyInsightService>();
builder.Services.AddScoped<ISupportRequestService, SupportRequestService>();
builder.Services.AddScoped<IWellbeingReportDataService, WellbeingReportDataService>();
builder.Services.AddScoped<IWellbeingEvidenceService, WellbeingEvidenceService>();
builder.Services.AddScoped<IParentGuidanceService, ParentGuidanceService>();
builder.Services.AddScoped<IAIContextService, AIContextService>();
builder.Services.AddScoped<IAIContextFormatter, AIContextFormatter>();
builder.Services.AddScoped<IAIMemoryService, AIMemoryService>();
builder.Services.AddScoped<IActionPlanService, ActionPlanService>();
builder.Services.AddScoped<IActionPlanSuggestionService, ActionPlanSuggestionService>();
builder.Services.AddScoped<IWellbeingReportValidator, WellbeingReportValidator>();
builder.Services.AddScoped<IAIReportValidationService, AIReportValidationService>();
builder.Services.AddScoped<IDailyWellbeingAnalysisService, DailyWellbeingAnalysisService>();
builder.Services.AddHostedService<DailyWellbeingBackgroundService>();
builder.Services.AddScoped<IEmotionalMemoryService, EmotionalMemoryService>();
builder.Services.AddHostedService<EmotionalObservationRetentionService>();
builder.Services.AddScoped<IAssessmentService, AssessmentService>();
builder.Services.AddScoped<IChatService, ChatService>();
builder.Services.AddScoped<IParentBuddyService, ParentBuddyService>();
builder.Services.Configure<LiveKitOptions>(builder.Configuration.GetSection(LiveKitOptions.SectionName));
builder.Services.AddScoped<ILiveKitTokenService, LiveKitTokenService>();
builder.Services.AddScoped<IVoiceSafetyService, VoiceSafetyService>();
builder.Services.AddScoped<IVoiceSessionService, VoiceSessionService>();
builder.Services.AddScoped<IVoiceContextService, VoiceContextService>();
builder.Services.AddScoped<IVoiceConversationService, VoiceConversationService>();
builder.Services.AddSingleton<ICapabilityRegistry>(_ => new CapabilityRegistry());
builder.Services.AddSingleton<ICapabilityParameterValidator, CapabilityParameterValidator>();
builder.Services.AddScoped<ICapabilityAuthorizationService, CapabilityAuthorizationService>();
builder.Services.AddSingleton<CapabilityObservabilityMetrics>();
builder.Services.AddScoped<IWorkflowPersistenceService, WorkflowPersistenceService>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.IActionExecutor, DotNet_Project.Services.Capabilities.Execution.ActionExecutor>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.IWorkerActionCoordinator, DotNet_Project.Services.Capabilities.Execution.WorkerActionCoordinator>();
builder.Services.AddScoped<IWorkerAgentClient, WorkerAgentClient>();
builder.Services.AddSingleton<IWorkerExecutionTokenService, WorkerExecutionTokenService>();
builder.Services.AddScoped<IMindCareContextService, MindCareContextService>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.BreathingStartHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.GameStartHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.JournalDraftHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.JournalSubmitHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.MoodRecordHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.NavigationOpenPageHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler>(_ =>
    new DotNet_Project.Services.Capabilities.Handlers.FixedNavigationHandler("navigation.open_journal", "/Child/Journal", "your journal"));
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler>(_ =>
    new DotNet_Project.Services.Capabilities.Handlers.FixedNavigationHandler("navigation.open_mood", "/Child/Mood", "mood check-in"));
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler>(_ =>
    new DotNet_Project.Services.Capabilities.Handlers.FixedNavigationHandler("navigation.open_insights", "/Child/Insights", "your wellbeing insights"));
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler>(_ =>
    new DotNet_Project.Services.Capabilities.Handlers.FixedNavigationHandler("navigation.open_parent_dashboard", "/Parent/Index", "the parent dashboard"));
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.ActivityRecommendHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.JournalGetEntriesHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.MoodGetTodayHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.MoodGetTrendsHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.AssessmentStartHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.AssessmentSubmitHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.AssessmentGetHistoryHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.InsightsGetChildSummaryHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.InsightsGetWeeklyHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.InsightsGetDailySummaryHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.ReportsGetLatestHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.ParentGetLinkedChildrenHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.ParentGetChildSummaryHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.ProfileGetCurrentHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.ActionPlanCreateHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.MemoryListHandler>();
builder.Services.AddScoped<DotNet_Project.Services.Capabilities.Execution.ICapabilityHandler, DotNet_Project.Services.Capabilities.Handlers.MemoryDeleteHandler>();
builder.Services.AddScoped<IParentActivityService, ParentActivityService>();

var app = builder.Build();

if (!app.Environment.IsDevelopment())
{
    app.UseExceptionHandler("/Home/Error");
    app.UseHsts();
}

app.UseHttpsRedirection();
app.UseRouting();
app.UseAuthentication();
app.UseAuthorization();
app.MapStaticAssets();
app.MapControllerRoute(name: "default", pattern: "{controller=Home}/{action=Index}/{id?}").WithStaticAssets();
app.MapGet("/health", async (ApplicationDbContext db, IConfiguration cfg) =>
{
    var activeVoiceSessions = await db.VoiceSessions.CountAsync(s => s.Status == "Active");
    var lkConfigured = !string.IsNullOrWhiteSpace(cfg["LiveKit:Url"] ?? cfg["LIVEKIT_URL"]) &&
                       !string.IsNullOrWhiteSpace(cfg["LiveKit:ApiKey"] ?? cfg["LIVEKIT_API_KEY"]) &&
                       !string.IsNullOrWhiteSpace(cfg["LiveKit:ApiSecret"] ?? cfg["LIVEKIT_API_SECRET"]);
    return Results.Ok(new
    {
        status = "ok",
        database = "sqlite",
        liveKitConfigured = lkConfigured,
        activeVoiceSessions,
        timestampUtc = DateTime.UtcNow
    });
});

// Initialize database schema and roles on startup
try
{
    await using var scope = app.Services.CreateAsyncScope();
    var db = scope.ServiceProvider.GetRequiredService<ApplicationDbContext>();

    if (db.Database.IsSqlite())
    {
        await db.Database.MigrateAsync();
    }
    else
    {
        try
        {
            await db.Database.MigrateAsync();
        }
        catch (Exception ex)
        {
            app.Logger.LogWarning(ex, "MySQL migration failed or skipped. If using MySQL, ensure the server is running and run 'dotnet ef database update'.");
        }
    }

    var roleManager = scope.ServiceProvider.GetRequiredService<RoleManager<IdentityRole>>();

    var actionExecutor = scope.ServiceProvider.GetRequiredService<DotNet_Project.Services.Capabilities.Execution.IActionExecutor>();
    var unimplemented = actionExecutor.FindUnimplementedEnabledCapabilities();
    if (unimplemented.Count > 0)
    {
        app.Logger.LogWarning("Enabled capabilities without registered handlers: {Capabilities}", string.Join(", ", unimplemented));
    }
    var userManager = scope.ServiceProvider.GetRequiredService<UserManager<ApplicationUser>>();
    await DbSeeder.SeedAsync(db, userManager, roleManager);
}
catch (Exception ex)
{
    app.Logger.LogWarning(ex, "MindCare database/roles initialization encountered an issue: {Message}", ex.Message);
}

app.Run();

void LoadDotEnv()
{
    if (string.Equals(Environment.GetEnvironmentVariable("ASPNETCORE_ENVIRONMENT"), "Testing", StringComparison.OrdinalIgnoreCase))
    {
        return;
    }

    var candidates = new[]
    {
        Path.Combine(Directory.GetCurrentDirectory(), ".env"),
        Path.Combine(Directory.GetCurrentDirectory(), "..", ".env"),
        Path.Combine(Directory.GetCurrentDirectory(), "..", "voice-agent", ".env"),
        Path.Combine(Directory.GetCurrentDirectory(), "voice-agent", ".env"),
        Path.Combine(AppContext.BaseDirectory, ".env")
    };

    foreach (var path in candidates)
    {
        if (File.Exists(path))
        {
            foreach (var line in File.ReadAllLines(path))
            {
                var trimmed = line.Trim();
                if (string.IsNullOrWhiteSpace(trimmed) || trimmed.StartsWith('#')) continue;
                var idx = trimmed.IndexOf('=');
                if (idx > 0)
                {
                    var key = trimmed[..idx].Trim();
                    var value = trimmed[(idx + 1)..].Trim().Trim('"', '\'');
                    if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable(key)))
                    {
                        Environment.SetEnvironmentVariable(key, value);
                    }
                    if (key.Equals("GEMINI_API_KEY", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("Gemini__ApiKey")))
                    {
                        Environment.SetEnvironmentVariable("Gemini__ApiKey", value);
                    }
                    if (key.Equals("GEMINI_MODEL", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("Gemini__Model")))
                    {
                        Environment.SetEnvironmentVariable("Gemini__Model", value);
                    }
                    if (key.Equals("DATABASE_PROVIDER", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("DatabaseProvider")))
                    {
                        Environment.SetEnvironmentVariable("DatabaseProvider", value);
                    }
                    if (key.Equals("LIVEKIT_URL", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("LiveKit__Url")))
                    {
                        Environment.SetEnvironmentVariable("LiveKit__Url", value);
                    }
                    if (key.Equals("LIVEKIT_API_KEY", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("LiveKit__ApiKey")))
                    {
                        Environment.SetEnvironmentVariable("LiveKit__ApiKey", value);
                    }
                    if (key.Equals("LIVEKIT_API_SECRET", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("LiveKit__ApiSecret")))
                    {
                        Environment.SetEnvironmentVariable("LiveKit__ApiSecret", value);
                    }
                    if (key.Equals("MINDCARE_SERVICE_TOKEN", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("LiveKit__ServiceToken")))
                    {
                        Environment.SetEnvironmentVariable("LiveKit__ServiceToken", value);
                    }
                    if (key.Equals("WORKER_AGENT_BASE_URL", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("WorkerAgent__BaseUrl")))
                    {
                        Environment.SetEnvironmentVariable("WorkerAgent__BaseUrl", value);
                    }
                    if (key.Equals("DEFAULT_CONNECTION", StringComparison.OrdinalIgnoreCase) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("ConnectionStrings__DefaultConnection")))
                    {
                        Environment.SetEnvironmentVariable("ConnectionStrings__DefaultConnection", value);
                    }
                }
            }
            break;
        }
    }
}

// Needed for WebApplicationFactory in integration tests
public partial class Program { }
