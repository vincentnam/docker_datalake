import React from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import ListBuckets from "./components/ListBuckets";
import BrowseBucket from "./components/BrowseBucket";
import Applications from "./components/Applications";
import AppLayout from "./Layout/AppLayout";
import "./App.css";
import Login from "./components/Login";
import PrivateRoute from "./components/Authentication/PrivateRoute";


const App = () => {
  return (
    <BrowserRouter>
      <AppLayout>
        <Routes>
          <Route path="/" element={<Login />} />
          <Route path="/buckets" element={<PrivateRoute requiredRoles={['user']}><ListBuckets /></PrivateRoute>} />
          <Route path="/buckets/:bucketName" element={<PrivateRoute requiredRoles={['user']}><BrowseBucket /></PrivateRoute>} />
          {/* Not /apps : /apps/<app>/ is the route of the applications themselves in nginx-proxy */}
          <Route path="/applications" element={<PrivateRoute requiredRoles={['user']}><Applications /></PrivateRoute>} />
          {/* Any unknown URL falls back on "/" : Login redirects to /buckets
              when a token is already stored. */}
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </AppLayout>
    </BrowserRouter>
  );
};




export default App;
