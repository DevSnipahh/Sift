fn main() {
    #[cfg(windows)]
    {
        let mut res = winres::WindowsResource::new();
        res.set_icon("static/Sift.ico")
            .set("ProductName", "Sift")
            .set("FileDescription", "Sift");
        res.compile().expect("Windows SDK required");
    }
}
