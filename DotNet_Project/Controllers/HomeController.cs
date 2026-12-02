using System.Diagnostics;
using DotNet_Project.Models;
using DotNet_Project.Services.Capabilities;
using Microsoft.AspNetCore.Mvc;

namespace DotNet_Project.Controllers
{
    public class HomeController(ICapabilityRegistry? capabilityRegistry = null) : Controller
    {
        public IActionResult Index()
        {
            return View();
        }

        public IActionResult Demo()
        {
            ViewBag.ChildCapabilities = capabilityRegistry?.Query("Child") ?? [];
            ViewBag.ParentCapabilities = capabilityRegistry?.Query("Parent") ?? [];
            return View();
        }

        public IActionResult Privacy()
        {
            return View();
        }

        [ResponseCache(Duration = 0, Location = ResponseCacheLocation.None, NoStore = true)]
        public IActionResult Error()
        {
            return View(new ErrorViewModel { RequestId = Activity.Current?.Id ?? HttpContext.TraceIdentifier });
        }
    }
}
