import React from 'react';
import { AuthProvider, useAuth } from './context/AuthContext';
import { CamerasProvider } from './context/CamerasContext';
import { AlertsProvider } from './context/AlertsContext';
import { LoginPage } from './components/auth/LoginPage';
import { AppShell } from './components/layout/AppShell';
import { ErrorBoundary } from './components/layout/ErrorBoundary';

const MainRouter: React.FC = () => {
  const { user, token, isLoading, startError } = useAuth();

  if (isLoading) {
    return (
      <div className="min-h-screen bg-slate-950 flex flex-col items-center justify-center text-slate-400">
        <div className="w-10 h-10 border-2 border-amber-500 border-t-transparent rounded-full animate-spin mb-4"></div>
        <p className="text-xs uppercase tracking-widest font-mono text-slate-500">Initializing MCVMS...</p>
      </div>
    );
  }

  if (startError) {
    return (
      <div role="alert" className="min-h-screen bg-slate-950 flex flex-col items-center justify-center text-center p-6">
        <h1 className="text-lg font-semibold text-white">MCVMS is not reachable</h1>
        <p className="mt-2 text-sm text-slate-400">{startError}</p>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="mt-5 px-4 py-2 bg-amber-500 hover:bg-amber-400 text-slate-950 text-sm font-semibold rounded-lg"
        >
          Try again
        </button>
      </div>
    );
  }

  if (!token || !user) {
    return <LoginPage />;
  }

  return (
    <CamerasProvider>
      <AlertsProvider>
        <AppShell />
      </AlertsProvider>
    </CamerasProvider>
  );
};

export default function App() {
  return (
    <ErrorBoundary>
      <AuthProvider>
        <MainRouter />
      </AuthProvider>
    </ErrorBoundary>
  );
}
