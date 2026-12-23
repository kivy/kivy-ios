from kivy_ios.toolchain import Recipe, ios_deployment_target, shprint, xcodebuild
import sh


class LibffiRecipe(Recipe):
    version = "3.4.8"
    url = "https://github.com/libffi/libffi/releases/download/v{version}/libffi-{version}.tar.gz"
    library = "build/Release-{plat.sdk}/libffi.a"
    include_per_platform = True
    include_dir = "build_{plat.name}/include"
    include_name = "ffi"

    def prebuild_platform(self, plat):
        if self.has_marker("patched"):
            return
        self.apply_patch("enable-tramp-build.patch")
        self.apply_patch("disable-armv7-xcodeproj.patch")
        target = ios_deployment_target()
        shprint(sh.sed,
                "-i.bak",
                "s/-miphoneos-version-min=7.0/-miphoneos-version-min={}/g".format(target),
                "generate-darwin-source-and-headers.py")
        shprint(sh.sed,
                "-i.bak",
                "s/IPHONEOS_DEPLOYMENT_TARGET = 8.0/IPHONEOS_DEPLOYMENT_TARGET = {}/g".format(target),
                "libffi.xcodeproj/project.pbxproj")
        shprint(sh.sed,
                "-i.bak",
                "s/build_target(ios_device_armv7_platform, platform_headers)/print('skipping armv7')/g",
                "generate-darwin-source-and-headers.py")
        shprint(sh.sed,
                "-i.bak",
                "s/build_target(ios_simulator_i386_platform, platform_headers)/print('Skipping i386')/g",
                "generate-darwin-source-and-headers.py")
        shprint(sh.sed,
                "-i.bak",
                "s/ -fembed-bitcode//g",
                "generate-darwin-source-and-headers.py")
        self.set_marker("patched")

    def build_platform(self, plat):
        python3 = sh.Command("python3")
        shprint(python3, "generate-darwin-source-and-headers.py", "--only-ios")
        xcodebuild(self.ctx.concurrent_xcodebuild,
                   "ONLY_ACTIVE_ARCH=NO",
                   "ARCHS={}".format(plat.arch),
                   "-sdk", plat.sdk,
                   "-project", "libffi.xcodeproj",
                   "-target", "libffi-iOS",
                   "-configuration", "Release")


recipe = LibffiRecipe()
