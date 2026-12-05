using System;
using Microsoft.EntityFrameworkCore.Migrations;

#nullable disable

namespace DotNet_Project.Data.Migrations
{
    /// <inheritdoc />
    public partial class AddEmotionalMemory : Migration
    {
        /// <inheritdoc />
        protected override void Up(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.AddColumn<DateTime>(
                name: "EmotionalMemoryChildAssentedAtUtc",
                table: "ChildProfiles",
                type: "TEXT",
                nullable: true);

            migrationBuilder.AddColumn<DateTime>(
                name: "EmotionalMemoryParentConsentedAtUtc",
                table: "ChildProfiles",
                type: "TEXT",
                nullable: true);

            migrationBuilder.CreateTable(
                name: "EmotionalObservations",
                columns: table => new
                {
                    Id = table.Column<int>(type: "INTEGER", nullable: false)
                        .Annotation("Sqlite:Autoincrement", true),
                    ChildProfileId = table.Column<int>(type: "INTEGER", nullable: false),
                    VoiceSessionId = table.Column<int>(type: "INTEGER", nullable: false),
                    SourceTurnId = table.Column<string>(type: "TEXT", maxLength: 64, nullable: false),
                    Origin = table.Column<string>(type: "TEXT", maxLength: 24, nullable: false),
                    State = table.Column<string>(type: "TEXT", maxLength: 40, nullable: false),
                    EvidenceStrength = table.Column<string>(type: "TEXT", maxLength: 16, nullable: false),
                    EvidenceQuality = table.Column<string>(type: "TEXT", maxLength: 16, nullable: false),
                    Uncertainty = table.Column<string>(type: "TEXT", maxLength: 16, nullable: false),
                    CorrectionStatus = table.Column<string>(type: "TEXT", maxLength: 16, nullable: false),
                    CreatedAtUtc = table.Column<DateTime>(type: "TEXT", nullable: false),
                    ExpiresAtUtc = table.Column<DateTime>(type: "TEXT", nullable: false),
                    CorrectedAtUtc = table.Column<DateTime>(type: "TEXT", nullable: true)
                },
                constraints: table =>
                {
                    table.PrimaryKey("PK_EmotionalObservations", x => x.Id);
                    table.ForeignKey(
                        name: "FK_EmotionalObservations_ChildProfiles_ChildProfileId",
                        column: x => x.ChildProfileId,
                        principalTable: "ChildProfiles",
                        principalColumn: "Id",
                        onDelete: ReferentialAction.Cascade);
                    table.ForeignKey(
                        name: "FK_EmotionalObservations_VoiceSessions_VoiceSessionId",
                        column: x => x.VoiceSessionId,
                        principalTable: "VoiceSessions",
                        principalColumn: "Id",
                        onDelete: ReferentialAction.Cascade);
                });

            migrationBuilder.CreateIndex(
                name: "IX_EmotionalObservations_ChildProfileId_CreatedAtUtc",
                table: "EmotionalObservations",
                columns: new[] { "ChildProfileId", "CreatedAtUtc" });

            migrationBuilder.CreateIndex(
                name: "IX_EmotionalObservations_ExpiresAtUtc",
                table: "EmotionalObservations",
                column: "ExpiresAtUtc");

            migrationBuilder.CreateIndex(
                name: "IX_EmotionalObservations_VoiceSessionId_SourceTurnId",
                table: "EmotionalObservations",
                columns: new[] { "VoiceSessionId", "SourceTurnId" },
                unique: true);
        }

        /// <inheritdoc />
        protected override void Down(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.DropTable(
                name: "EmotionalObservations");

            migrationBuilder.DropColumn(
                name: "EmotionalMemoryChildAssentedAtUtc",
                table: "ChildProfiles");

            migrationBuilder.DropColumn(
                name: "EmotionalMemoryParentConsentedAtUtc",
                table: "ChildProfiles");
        }
    }
}
