// A single typed boundary for the two backends. Only these methods borrow
// the guest scratch area. No guest call can overlap such a borrow.
pub use backend::Machine;

impl Machine {
    pub fn write(&mut self, bytes: &[u8]) -> super::Result<()> {
        self.scratch(bytes.len())?.copy_from_slice(bytes);
        Ok(())
    }
}

#[cfg(not(feature = "aot"))]
mod backend {
    use crate::Result;
    use wasmi::{Instance, Memory, Store};

    pub struct Machine {
        store: Store<()>,
        instance: Instance,
        memory: Memory,
        scratch: usize,
    }

    impl Machine {
        pub fn start(limit: u64) -> Result<Self> {
            let image = include_bytes!(env!("KL_JS_WASM"));
            let (store, instance, memory, scratch) = crate::vm::start(image, limit)?;
            Ok(Self {
                store,
                instance,
                memory,
                scratch,
            })
        }

        pub fn get_fuel(&self) -> Result<u64> {
            Ok(self.store.get_fuel()?)
        }

        pub fn set_fuel(&mut self, limit: u64) -> Result<()> {
            Ok(self.store.set_fuel(limit)?)
        }

        pub fn invoke(&mut self, name: &'static str, arg: i32) -> Result<i32> {
            let f = self
                .instance
                .get_typed_func::<i32, i32>(&self.store, name)?;
            Ok(f.call(&mut self.store, arg)?)
        }

        pub fn scratch(&mut self, len: usize) -> Result<&mut [u8]> {
            self.memory
                .data_mut(&mut self.store)
                .get_mut(self.scratch..self.scratch + len)
                .ok_or_else(|| "scratch".into())
        }
    }
}

#[cfg(feature = "aot")]
mod backend {
    use crate::Result;
    use std::ffi::{c_char, CString};
    use std::marker::PhantomData;
    use std::sync::atomic::{AtomicBool, Ordering};

    extern "C" {
        fn kl_start(fuel: u64) -> i32;
        fn kl_get_fuel() -> u64;
        fn kl_set_fuel(limit: u64);
        fn kl_scratch(len: u32) -> *mut u8;
        fn kl_invoke(name: *const c_char, arg: i32) -> i32;
    }

    // The C runtime owns a single instance. Make construction one-shot and
    // prevent moving it to a different thread (trap state is thread local).
    pub struct Machine(PhantomData<*mut ()>);

    impl Machine {
        pub fn start(limit: u64) -> Result<Self> {
            static STARTED: AtomicBool = AtomicBool::new(false);
            if STARTED.swap(true, Ordering::Relaxed) || unsafe { kl_start(limit) } != 0 {
                return Err("init".into());
            }
            Ok(Self(PhantomData))
        }

        pub fn get_fuel(&self) -> Result<u64> {
            Ok(unsafe { kl_get_fuel() })
        }

        pub fn set_fuel(&mut self, limit: u64) -> Result<()> {
            unsafe { kl_set_fuel(limit) };
            Ok(())
        }

        pub fn invoke(&mut self, name: &'static str, arg: i32) -> Result<i32> {
            let name = CString::new(name)?;
            let n = unsafe { kl_invoke(name.as_ptr(), arg) };
            if n < 0 {
                return Err("guest".into());
            }
            Ok(n)
        }

        pub fn scratch(&mut self, len: usize) -> Result<&mut [u8]> {
            if len > crate::MAX_INPUT {
                return Err("scratch limit".into());
            }
            // C validates offset + length against the current linear memory.
            // The exclusive borrow prevents growth until this slice expires.
            let ptr = unsafe { kl_scratch(len as u32) };
            if ptr.is_null() {
                return Err("scratch".into());
            }
            Ok(unsafe { std::slice::from_raw_parts_mut(ptr, len) })
        }
    }
}
