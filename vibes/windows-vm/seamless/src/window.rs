use std::cell::{Cell, RefCell};
use std::rc::Rc;

use gtk::cairo::{Context, Format, ImageSurface, Operator};
use gtk::prelude::*;

/// A window in niri. The screen of the VM is a single widget that moves to the window with the focus.
/// On top of it lies a still picture, which is what remains once the widget has moved on.
pub struct Window {
    pub toplevel: gtk::Window,
    screen: gtk::Layout,
    still: gtk::DrawingArea,
    picture: Rc<RefCell<Option<ImageSurface>>>,
    fullscreen: Cell<bool>,
}

impl Window {
    pub fn new(app_id: &str, title: &str, size: Option<(i32, i32)>, resizable: bool) -> Window {
        let toplevel = gtk::Window::new(gtk::WindowType::Toplevel);
        toplevel.set_decorated(false);
        toplevel.set_title(title);
        let screen = gtk::Layout::new(gtk::Adjustment::NONE, gtk::Adjustment::NONE);
        let still = gtk::DrawingArea::new();
        let overlay = gtk::Overlay::new();
        overlay.add(&screen);
        overlay.add_overlay(&still);
        toplevel.add(&overlay);

        let picture: Rc<RefCell<Option<ImageSurface>>> = Rc::default();
        let source = picture.clone();
        still.connect_draw(move |_, context| {
            context.set_source_rgb(0.0, 0.0, 0.0);
            let _ = context.paint();
            if let Some(picture) = &*source.borrow()
                && context.set_source_surface(picture, 0.0, 0.0).is_ok()
            {
                let _ = context.paint();
            }
            glib::Propagation::Stop
        });

        if let Some((width, height)) = size.filter(|size| size.0 > 0 && size.1 > 0) {
            if resizable {
                toplevel.set_default_size(width, height);
            } else {
                // niri lets windows float that cannot be resized.
                let hints = gdk::WindowHints::MIN_SIZE | gdk::WindowHints::MAX_SIZE;
                let geometry =
                    gdk::Geometry::new(width, height, width, height, 0, 0, 0, 0, 0.0, 0.0, gdk::Gravity::NorthWest);
                toplevel.set_geometry_hints(gtk::Widget::NONE, Some(&geometry), hints);
                toplevel.set_default_size(width, height);
            }
        }
        // GTK has no app ID per window, but reads this when the window appears.
        glib::set_prgname(Some(app_id));
        gdk::set_program_class(app_id);
        toplevel.show_all();
        Window {
            toplevel,
            screen,
            still,
            picture,
            fullscreen: Cell::new(false),
        }
    }

    pub fn size(&self) -> (i32, i32) {
        (self.screen.allocated_width(), self.screen.allocated_height())
    }

    pub fn connect_resized(&self, changed: impl Fn() + 'static) {
        self.screen.connect_size_allocate(move |_, _| changed());
    }

    pub fn set_fullscreen(&self, fullscreen: bool) {
        if self.fullscreen.replace(fullscreen) != fullscreen {
            if fullscreen { self.toplevel.fullscreen() } else { self.toplevel.unfullscreen() }
        }
    }

    pub fn holds(&self, display: &gtk::Widget) -> bool {
        display.parent().as_ref() == Some(self.screen.upcast_ref())
    }

    pub fn take_in(&self, display: &gtk::Widget) {
        self.screen.put(display, 0, 0);
        display.show();
    }

    pub fn let_go(&self, display: &gtk::Widget) {
        self.screen.remove(display);
    }

    pub fn is_live(&self) -> bool {
        !self.still.is_visible()
    }

    pub fn go_live(&self) {
        self.still.hide();
        *self.picture.borrow_mut() = None;
    }

    pub fn cover(&self) {
        self.still.show();
    }

    pub fn freeze(&self, display: &gtk::Widget) {
        let (width, height) = self.size();
        if let Ok(picture) = ImageSurface::create(Format::Rgb24, width, height)
            && let Ok(context) = Context::new(&picture)
        {
            display.draw(&context);
            context.set_operator(Operator::HslSaturation);
            context.set_source_rgb(0.5, 0.5, 0.5);
            let _ = context.paint();
            drop(context);
            *self.picture.borrow_mut() = Some(picture);
        }
        self.still.show();
        self.still.queue_draw();
    }
}
